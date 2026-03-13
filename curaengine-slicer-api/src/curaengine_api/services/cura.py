"""CuraEngine service - command building, 3MF processing, G-code post-processing."""

import ast
import configparser
import json
import logging
import math
import operator
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from ..models import EXTRUDER_ONLY_SETTINGS, INFILL_PATTERN_MULTIPLIERS

logger = logging.getLogger(__name__)


# ========================================
# CuraEngine Command Building
# ========================================

def build_curaengine_command(
    input_model_path: Path,
    output_gcode_path: Path,
    settings: dict[str, Any],
    definition_paths: list[Path],
    thread_count: int = 1,
) -> list[str]:
    """Build the CuraEngine command line."""
    clamped_threads = max(1, min(int(thread_count or 1), 9))
    command = ["CuraEngine", "slice", f"-m{clamped_threads}"]

    for definition_path in definition_paths:
        command.extend(["-j", str(definition_path)])

    command.extend(["-l", str(input_model_path), "-o", str(output_gcode_path)])

    global_settings: dict[str, Any] = {}
    extruder_settings: dict[str, Any] = {}

    for key, value in settings.items():
        if key in EXTRUDER_ONLY_SETTINGS:
            extruder_settings[key] = value
        else:
            global_settings[key] = value

    for key, value in global_settings.items():
        command.extend(["-s", f"{key}={_serialize_setting_value(value)}"])

    if extruder_settings:
        command.append("-e0")
        for key, value in extruder_settings.items():
            command.extend(["-s", f"{key}={_serialize_setting_value(value)}"])
        command.append("-g")

    return command


def _serialize_setting_value(value: Any) -> str:
    """Serialize a setting value for CuraEngine command line."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def run_curaengine(command: list[str], timeout: int = 600) -> tuple[bool, str, str]:
    """Execute CuraEngine and return (success, stdout, stderr).
    
    Redirects verbose output to temp files (not pipes) to avoid blocking
    when CuraEngine produces large amounts of log output.
    CuraEngine 5.6 writes verbose logs to stdout, not stderr.
    """
    import tempfile as _tempfile
    stdout_path = Path(_tempfile.mktemp(suffix='.cura.stdout'))
    stderr_path = Path(_tempfile.mktemp(suffix='.cura.stderr'))
    try:
        with open(stdout_path, 'wb') as fout, open(stderr_path, 'wb') as ferr:
            result = subprocess.run(
                command, check=True,
                stdout=fout, stderr=ferr,
                timeout=timeout,
            )
        stdout_text = stdout_path.read_text(errors='replace').strip()
        stderr_text = stderr_path.read_text(errors='replace').strip()
        return True, stdout_text, stderr_text
    except subprocess.CalledProcessError:
        stdout_text = stdout_path.read_text(errors='replace').strip() if stdout_path.exists() else ""
        stderr_text = stderr_path.read_text(errors='replace').strip() if stderr_path.exists() else ""
        return False, stdout_text, stderr_text
    except subprocess.TimeoutExpired:
        # Read last lines from both stdout and stderr for diagnostics
        # (CuraEngine 5.6 writes verbose logs to stdout, not stderr)
        partial = ""
        for p in [stdout_path, stderr_path]:
            if p.exists() and p.stat().st_size > 0:
                lines = p.read_text(errors='replace').strip().splitlines()
                tail = lines[-30:] if len(lines) > 30 else lines
                partial = "\n".join(tail)
                break
        logger.error(f"CuraEngine timed out after {timeout}s. Last output:\n{partial}")
        return False, "", f"Slicing timed out after {timeout}s"
    finally:
        stdout_path.unlink(missing_ok=True)
        stderr_path.unlink(missing_ok=True)


# ========================================
# Settings & Quality Profiles
# ========================================

def load_quality_profile(profile_path: Path) -> dict[str, Any]:
    """Load settings from a .inst.cfg quality profile."""
    parser = configparser.ConfigParser()
    parser.read(profile_path)
    if not parser.has_section("values"):
        return {}
    return {key: _parse_profile_value(value) for key, value in parser.items("values")}


def _parse_profile_value(raw_value: str) -> Any:
    """Parse a value from a quality profile."""
    lowered = raw_value.strip().lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    try:
        if "." in lowered or "e" in lowered:
            return float(raw_value)
        return int(raw_value)
    except ValueError:
        return raw_value.strip()


def calculate_infill_line_distance(
    density: float,
    pattern: Optional[str] = None,
    line_width: Optional[float] = None,
) -> float:
    """Calculate infill_line_distance from infill_sparse_density percentage."""
    if density <= 0:
        raise ValueError("Density must be positive")
    
    pattern = pattern or 'grid'
    multiplier = INFILL_PATTERN_MULTIPLIERS.get(pattern, 1)
    effective_line_width = line_width if line_width else 0.4
    
    return (effective_line_width * 100) / density * multiplier


# ========================================
# G-code Post-Processing
# ========================================

def substitute_gcode_placeholders(gcode_path: Path, machine_def: dict, extruder_def: dict) -> None:
    """
    Substitute {setting_name} placeholders in G-code (start/end gcode).
    
    The Cura frontend normally does this, but CuraEngine standalone doesn't.
    Handles both {setting_name} and {setting_name, extruder_nr} formats.
    """
    def _collect_defaults(data: Any, values: dict) -> None:
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, dict) and 'default_value' in value:
                    values.setdefault(key, value['default_value'])
                if isinstance(value, (dict, list)):
                    _collect_defaults(value, values)
        elif isinstance(data, list):
            for item in data:
                _collect_defaults(item, values)

    # Collect all setting values from both definitions
    setting_values: dict[str, Any] = {}
    _collect_defaults(machine_def, setting_values)
    _collect_defaults(extruder_def, setting_values)

    try:
        content = gcode_path.read_text(encoding="utf-8")
    except Exception:
        return

    def _replace_placeholder(match: re.Match) -> str:
        inner = match.group(1).strip()
        # Handle {setting_name, extruder_nr} format -- ignore extruder number
        setting_name = inner.split(",")[0].strip()
        if setting_name in setting_values:
            return str(setting_values[setting_name])
        return match.group(0)  # Leave unresolved placeholders as-is

    # Replace {placeholder} patterns, but NOT G-code comments or existing commands
    # Only match { } that contain valid setting-name characters (alphanumeric + underscore)
    updated = re.sub(r'\{(\w[\w\s,]*)\}', _replace_placeholder, content)

    if updated != content:
        gcode_path.write_text(updated, encoding="utf-8")
        logger.info("Substituted G-code placeholders in start/end gcode")


# Bed calibration command patterns (Klipper and Marlin)
_BED_CALIBRATION_PATTERNS = (
    re.compile(r"^\s*BED_MESH_CALIBRATE", re.IGNORECASE),   # Klipper
    re.compile(r"^\s*G29\b", re.IGNORECASE),                # Marlin auto bed leveling
    re.compile(r"^\s*M420\s+S1\b", re.IGNORECASE),          # Marlin load/enable mesh
)


def apply_bed_autocalibration_override(
    gcode_path: Path,
    run_bed_autocalibration: bool,
) -> None:
    """
    Enable or disable bed auto-calibration in the output G-code.
    
    When run_bed_autocalibration is False (default): comment out any bed
    calibration commands (BED_MESH_CALIBRATE, G29, M420 S1) regardless of
    what the user's 3MF profile contained.
    
    When run_bed_autocalibration is True: leave G-code unchanged (user's 3MF
    calibration, if present, will run).
    """
    if run_bed_autocalibration:
        return

    try:
        raw = gcode_path.read_text(encoding="utf-8")
    except Exception:
        return

    lines = raw.splitlines(keepends=True)
    updated_lines: list[str] = []
    changed = False

    for line in lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith(";"):
            updated_lines.append(line)
            continue

        is_calibration = any(pat.search(line) for pat in _BED_CALIBRATION_PATTERNS)
        if is_calibration:
            # Preserve indentation, comment out with a clear marker
            indent = line[: len(line) - len(stripped)]
            commented = f"{indent}; [claw3d] Bed calibration disabled by request: {stripped.rstrip()}\n"
            updated_lines.append(commented)
            changed = True
        else:
            updated_lines.append(line)

    if changed:
        gcode_path.write_text("".join(updated_lines), encoding="utf-8")
        logger.info("Disabled bed auto-calibration in start G-code")


def clamp_gcode_temperatures(gcode_path: Path, minimum_temperature: Optional[float]) -> None:
    """Clamp temperatures in G-code to prevent 0°C commands."""
    if minimum_temperature is None:
        return

    try:
        min_temp = float(minimum_temperature)
    except (TypeError, ValueError):
        return

    if not math.isfinite(min_temp) or min_temp <= 0:
        return

    try:
        raw = gcode_path.read_text(encoding="utf-8")
    except Exception:
        return

    lines = raw.splitlines()
    changed = False
    in_shutdown = False
    updated_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        lower = stripped.lower()
        if "turn-off hotend" in lower or stripped.startswith(";end"):
            in_shutdown = True

        if stripped.startswith("M104") or stripped.startswith("M109"):
            match = re.search(r"S(-?\d+(?:\.\d+)?)", stripped)
            if match:
                try:
                    target = float(match.group(1))
                except ValueError:
                    target = None
                if target is not None:
                    should_adjust = False
                    if target <= 0 and not in_shutdown and "turn-off" not in lower:
                        should_adjust = True
                    elif 0 < target < min_temp and not in_shutdown:
                        should_adjust = True

                    if should_adjust:
                        replacement = f"S{min_temp:g}"
                        line = re.sub(r"S(-?\d+(?:\.\d+)?)", replacement, line, count=1)
                        changed = True

        updated_lines.append(line)

    if changed:
        gcode_path.write_text("\n".join(updated_lines) + ("\n" if raw.endswith("\n") else ""), encoding="utf-8")


def add_claw3d_header(gcode_path: Path) -> dict[str, Any]:
    """
    Add claw3d branding to G-code header and parse print estimates.
    
    Returns dict with parsed estimates: time_seconds, time_formatted, 
    filament_meters, filament_grams, layer_count.
    """
    estimates: dict[str, Any] = {
        "time_seconds": None,
        "time_formatted": None,
        "filament_meters": None,
        "filament_grams": None,
        "layer_count": None,
    }
    
    try:
        raw = gcode_path.read_text(encoding="utf-8")
    except Exception:
        return estimates
    
    lines = raw.splitlines()
    updated_lines: list[str] = []
    header_added = False
    
    last_time_elapsed = None
    max_e_value = 0.0
    current_e_offset = 0.0
    last_e_value = 0.0
    is_absolute_extrusion = True
    
    for line in lines:
        stripped = line.strip()
        
        if not stripped.startswith(";"):
            if stripped.startswith("M82"):
                is_absolute_extrusion = True
            elif stripped.startswith("M83"):
                is_absolute_extrusion = False
            elif stripped.startswith("G92"):
                e_match = re.search(r'E(-?\d+\.?\d*)', stripped)
                if e_match:
                    reset_value = float(e_match.group(1))
                    if is_absolute_extrusion:
                        current_e_offset += last_e_value
                    last_e_value = reset_value
            elif stripped.startswith("G0") or stripped.startswith("G1"):
                e_match = re.search(r'E(-?\d+\.?\d*)', stripped)
                if e_match:
                    e_value = float(e_match.group(1))
                    if is_absolute_extrusion:
                        last_e_value = e_value
                        total_e = current_e_offset + e_value
                        if total_e > max_e_value:
                            max_e_value = total_e
                    else:
                        if e_value > 0:
                            max_e_value += e_value
        
        if stripped.startswith(";TIME_ELAPSED:"):
            try:
                last_time_elapsed = float(stripped.split(":")[1])
            except (ValueError, IndexError):
                pass
        elif stripped.startswith(";LAYER_COUNT:"):
            try:
                estimates["layer_count"] = int(stripped.split(":")[1])
            except (ValueError, IndexError):
                pass
        
        if not header_added and stripped.startswith(";Generated with Cura"):
            updated_lines.append(line)
            updated_lines.append(";Sliced using claw3d slicer API")
            updated_lines.append(f";claw3d slicing timestamp: {datetime.utcnow().isoformat()}Z")
            header_added = True
            continue
        
        updated_lines.append(line)
    
    # Parse time estimate
    if last_time_elapsed is not None and last_time_elapsed > 0:
        time_sec = int(last_time_elapsed)
        estimates["time_seconds"] = time_sec
        hours = time_sec // 3600
        minutes = (time_sec % 3600) // 60
        if hours > 0:
            estimates["time_formatted"] = f"{hours}h {minutes}m"
        else:
            estimates["time_formatted"] = f"{minutes}m"
    
    # Parse filament estimate
    if max_e_value > 0:
        filament_meters = max_e_value / 1000.0
        estimates["filament_meters"] = round(filament_meters, 3)
        filament_radius_mm = 1.75 / 2
        volume_mm3 = math.pi * (filament_radius_mm ** 2) * max_e_value
        weight_grams = volume_mm3 * 0.00124
        estimates["filament_grams"] = round(weight_grams, 1)
    
    if not header_added:
        updated_lines.insert(0, f";claw3d slicing timestamp: {datetime.utcnow().isoformat()}Z")
        updated_lines.insert(0, ";Sliced using claw3d slicer API")
    
    try:
        gcode_path.write_text("\n".join(updated_lines) + ("\n" if raw.endswith("\n") else ""), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Failed to add claw3d header: {e}")
    
    if estimates["time_formatted"]:
        logger.info(f"Print time estimate: {estimates['time_formatted']} ({estimates['time_seconds']}s)")
    if estimates["filament_meters"] is not None and estimates["filament_meters"] > 0:
        logger.info(f"Filament estimate: {estimates['filament_meters']:.2f}m ({estimates['filament_grams']:.1f}g)")
    if estimates["layer_count"]:
        logger.info(f"Layer count: {estimates['layer_count']}")
    
    return estimates


# ========================================
# 3MF Processing & Cura Expression Evaluation
# ========================================

class UndefinedVariableError(ValueError):
    """Raised when a variable cannot be resolved during expression evaluation."""
    pass


def detect_cura_files_in_3mf(cura_dir: Path) -> dict[str, Any]:
    """
    Detect all relevant files from a Cura folder in a 3MF export.
    
    Returns dict with keys:
    - machine_json: Machine definition (.def.json with type=machine) [REQUIRED]
    - extruder_json: Extruder definition (.def.json with type=extruder) [REQUIRED]
    - machine_cfg: Machine quality_changes (.inst.cfg) [optional]
    - extruder_cfg: Extruder quality_changes (.inst.cfg with position) [optional]
    - machine_settings_cfg: Machine definition_changes (.inst.cfg) - contains machine_start_gcode, etc.
    - extruder_settings_cfg: Extruder definition_changes (.inst.cfg) - contains extruder start/end codes
    - global_cfg: Machine global config (.global.cfg) - contains custom machine name
    """
    result: dict[str, Any] = {
        "machine_json": None,
        "extruder_json": None,
        "machine_cfg": None,
        "extruder_cfg": None,
        "machine_settings_cfg": None,
        "extruder_settings_cfg": None,
        "global_cfg": None,
    }
    
    # Find JSON definition files
    for json_file in cura_dir.glob("*.def.json"):
        try:
            with open(json_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                metadata = data.get("metadata", {})
                
                if metadata.get("type") == "machine":
                    result["machine_json"] = json_file
                elif metadata.get("type") == "extruder":
                    result["extruder_json"] = json_file
        except Exception as e:
            logger.warning(f"Could not parse {json_file}: {e}")
    
    # Find .global.cfg file (contains custom machine name)
    for global_cfg in cura_dir.glob("*.global.cfg"):
        result["global_cfg"] = global_cfg
        break  # Usually only one
    
    # Find .inst.cfg files (quality_changes and definition_changes)
    for cfg_file in cura_dir.glob("*.inst.cfg"):
        try:
            config = configparser.ConfigParser()
            config.read(cfg_file, encoding="utf-8")
            
            if not config.has_section("metadata"):
                continue
                
            metadata_type = config.get("metadata", "type", fallback=None)
            definition = config.get("general", "definition", fallback="")
            
            # quality_changes - user's print quality customizations
            if metadata_type == "quality_changes":
                has_position = config.has_option("metadata", "position")
                
                if has_position and result["extruder_cfg"] is None:
                    result["extruder_cfg"] = cfg_file
                elif not has_position and result["machine_cfg"] is None:
                    result["machine_cfg"] = cfg_file
            
            # definition_changes - machine/extruder setting overrides (start/end gcode, dimensions, etc.)
            elif metadata_type == "definition_changes":
                # Check what definition this is for
                if result["machine_json"]:
                    # .def.json is a double extension; Path.stem only strips .json,
                    # leaving "creality_k1max.def" instead of "creality_k1max".
                    machine_name = result["machine_json"].stem.removesuffix(".def")
                    if definition == machine_name:
                        result["machine_settings_cfg"] = cfg_file
                        continue
                
                # Extruder definition changes (definition is typically "fdmextruder" or similar)
                if "extruder" in definition.lower():
                    result["extruder_settings_cfg"] = cfg_file
                    
        except Exception as e:
            logger.warning(f"Could not parse {cfg_file}: {e}")
    
    # Validate we found the essential JSON files
    if result["machine_json"] is None:
        raise ValueError("Could not find machine definition JSON (.def.json with type=machine) in 3MF Cura folder")
    if result["extruder_json"] is None:
        raise ValueError("Could not find extruder definition JSON (.def.json with type=extruder) in 3MF Cura folder")
    
    # Log what we found
    logger.info("Detected Cura files in 3MF:")
    logger.info(f"  machine_json: {result['machine_json'].name if result['machine_json'] else 'None'}")
    logger.info(f"  extruder_json: {result['extruder_json'].name if result['extruder_json'] else 'None'}")
    logger.info(f"  machine_cfg (quality_changes): {result['machine_cfg'].name if result['machine_cfg'] else 'None'}")
    logger.info(f"  extruder_cfg (quality_changes): {result['extruder_cfg'].name if result['extruder_cfg'] else 'None'}")
    logger.info(f"  machine_settings_cfg (definition_changes): {result['machine_settings_cfg'].name if result['machine_settings_cfg'] else 'None'}")
    logger.info(f"  extruder_settings_cfg (definition_changes): {result['extruder_settings_cfg'].name if result['extruder_settings_cfg'] else 'None'}")
    logger.info(f"  global_cfg: {result['global_cfg'].name if result['global_cfg'] else 'None'}")
    
    return result


def safe_eval_expression(expr: str, variables: dict[str, Any]) -> Any:
    """Safely evaluate a Cura expression using AST."""
    def safe_map(func, iterable):
        return list(map(func, iterable))

    allowed_functions = {
        'max': max, 'min': min, 'bool': bool, 'int': int, 'float': float,
        'any': any, 'all': all, 'round': round, 'ceil': math.ceil,
        'tan': math.tan, 'radians': math.radians, 'floor': math.floor,
        'sum': sum, 'map': safe_map, 'len': len,
    }

    allowed_names = {**variables, **allowed_functions}

    allowed_nodes = {
        ast.Expression, ast.Constant, ast.BinOp, ast.UnaryOp,
        ast.BoolOp, ast.Compare, ast.IfExp, ast.Call, ast.Name, ast.Load,
        ast.List, ast.Tuple, ast.Dict, ast.Subscript, ast.Index, ast.Slice,
        ast.Expr,
    }

    allowed_operators = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod, ast.Pow: operator.pow,
        ast.LShift: operator.lshift, ast.RShift: operator.rshift,
        ast.BitOr: operator.or_, ast.BitXor: operator.xor, ast.BitAnd: operator.and_,
        ast.UAdd: operator.pos, ast.USub: operator.neg,
        ast.Eq: operator.eq, ast.NotEq: operator.ne,
        ast.Lt: operator.lt, ast.LtE: operator.le,
        ast.Gt: operator.gt, ast.GtE: operator.ge,
        ast.Is: operator.is_, ast.IsNot: operator.is_not,
        ast.In: lambda left, right: operator.contains(right, left),
        ast.NotIn: lambda left, right: not operator.contains(right, left),
        ast.And: lambda a, b: a and b, ast.Or: lambda a, b: a or b,
        ast.Not: operator.not_,
    }

    def eval_node(node):
        if type(node) not in allowed_nodes:
            raise ValueError(f"Unsupported expression: {ast.dump(node)}")
        if isinstance(node, ast.Expression):
            return eval_node(node.body)
        elif isinstance(node, ast.Constant):
            return node.value
        elif isinstance(node, ast.BinOp):
            left = eval_node(node.left)
            right = eval_node(node.right)
            op = allowed_operators[type(node.op)]
            return op(left, right)
        elif isinstance(node, ast.UnaryOp):
            operand = eval_node(node.operand)
            op = allowed_operators[type(node.op)]
            return op(operand)
        elif isinstance(node, ast.BoolOp):
            values_list = [eval_node(v) for v in node.values]
            op = allowed_operators[type(node.op)]
            result = values_list[0]
            for v in values_list[1:]:
                result = op(result, v)
            return result
        elif isinstance(node, ast.Compare):
            left = eval_node(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = eval_node(comparator)
                op_func = allowed_operators[type(op)]
                if not op_func(left, right):
                    return False
                left = right
            return True
        elif isinstance(node, ast.IfExp):
            condition = eval_node(node.test)
            if condition:
                return eval_node(node.body)
            else:
                return eval_node(node.orelse)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
                if func_name not in allowed_functions:
                    raise ValueError(f"Use of function '{func_name}' not allowed")
                func = allowed_functions[func_name]
                args = [eval_node(arg) for arg in node.args]
                return func(*args)
            else:
                raise ValueError(f"Unsupported function call: {ast.dump(node.func)}")
        elif isinstance(node, ast.Name):
            if node.id in allowed_names:
                return allowed_names[node.id]
            else:
                raise UndefinedVariableError(node.id)
        elif isinstance(node, ast.List):
            return [eval_node(el) for el in node.elts]
        elif isinstance(node, ast.Tuple):
            return tuple(eval_node(el) for el in node.elts)
        elif isinstance(node, ast.Dict):
            return {eval_node(k): eval_node(v) for k, v in zip(node.keys, node.values)}
        elif isinstance(node, ast.Subscript):
            value = eval_node(node.value)
            index = eval_node(node.slice)
            return value[index]
        elif isinstance(node, ast.Index):
            return eval_node(node.value)
        elif isinstance(node, ast.Slice):
            lower = eval_node(node.lower) if node.lower else None
            upper = eval_node(node.upper) if node.upper else None
            step = eval_node(node.step) if node.step else None
            return slice(lower, upper, step)
        else:
            raise ValueError(f"Unsupported expression: {ast.dump(node)}")

    node = ast.parse(expr, mode='eval')
    return eval_node(node)


def preprocess_cura_expression(expr: str, values: dict[str, Any]) -> str:
    """Preprocess Cura expression syntax before evaluation."""
    expr = re.sub(r"resolveOrValue\(\s*['\"](\w+)['\"]\s*\)", r'\1', expr)
    expr = re.sub(
        r"extruderValues\(\s*['\"](\w+)['\"]\s*\)",
        lambda m: f"[{values.get(m.group(1), '0')}]",
        expr
    )
    expr = re.sub(
        r"extruderValue\s*\(\s*[^,]+,\s*['\"]([^'\"]+)['\"]\s*\)",
        r"\1",
        expr
    )
    expr = re.sub(
        r"anyExtruderWithMaterial\s*\(\s*['\"]([^'\"]+)['\"]\s*\)",
        r"\1",
        expr
    )
    expr = expr.replace("math.", "")
    return expr


def convert_value_to_type(value: Any) -> Any:
    """Convert a string value to its appropriate Python type."""
    if isinstance(value, (int, float, bool)):
        return value
    val_str = str(value).strip()
    val_lower = val_str.lower()
    if val_lower == 'true':
        return True
    elif val_lower == 'false':
        return False
    try:
        int_value = int(val_str)
        if '.' not in val_str:
            return int_value
    except ValueError:
        pass
    try:
        return float(val_str)
    except ValueError:
        return val_str


def parse_inst_cfg(cfg_path: Optional[Path]) -> dict[str, str]:
    """Parse a .inst.cfg file and return the [values] section."""
    if cfg_path is None or not cfg_path.exists():
        return {}
    
    # Use RawConfigParser to avoid interpolation issues with G-code containing % characters
    config = configparser.RawConfigParser()
    config.optionxform = str  # Preserve case
    config.read(cfg_path, encoding="utf-8")
    values = {}
    if config.has_section('values'):
        for key, value in config.items('values'):
            values[key] = value
    return values


def inject_setting_override(data: Any, setting_name: str, setting_value: Any) -> bool:
    """
    Recursively inject a setting override directly into a definition data structure.
    Updates the 'default_value' field for the specified setting.
    Returns True if the setting was found and updated.
    """
    if isinstance(data, dict):
        for key, value in data.items():
            if key == setting_name and isinstance(value, dict) and 'default_value' in value:
                value['default_value'] = setting_value
                # Truncate long values (like G-code) for logging
                display_value = str(setting_value)
                if len(display_value) > 80:
                    display_value = display_value[:77] + "..."
                logger.info(f"Injected override: {setting_name} = {display_value}")
                return True
            elif isinstance(value, (dict, list)):
                if inject_setting_override(value, setting_name, setting_value):
                    return True
    elif isinstance(data, list):
        for item in data:
            if inject_setting_override(item, setting_name, setting_value):
                return True
    return False


def log_definition_diagnostics(machine_def: dict, extruder_def: dict) -> None:
    """Log key settings from the definition JSONs for debugging slicing issues."""
    diag_keys = [
        "machine_width", "machine_depth", "machine_height",
        "support_enable", "support_structure", "support_angle",
        "adhesion_type", "fill_outline_gaps",
        "arcwelder_enable", "carve_multiple_volumes",
        "skin_monotonic", "relative_extrusion",
        "acceleration_enabled", "jerk_enabled", "jerk_travel_enabled",
        "speed_print", "speed_travel", "speed_wall", "speed_wall_x",
        "acceleration_print", "acceleration_travel",
        "inset_direction", "line_width",
        "combing_mode", "retraction_combing",
        "layer_height", "layer_height_0",
        "machine_gcode_flavor",
    ]

    def _find(data: Any, name: str) -> Any:
        if isinstance(data, dict):
            for key, value in data.items():
                if key == name and isinstance(value, dict) and "default_value" in value:
                    return value["default_value"]
                if isinstance(value, (dict, list)):
                    result = _find(value, name)
                    if result is not None:
                        return result
        elif isinstance(data, list):
            for item in data:
                result = _find(item, name)
                if result is not None:
                    return result
        return None

    parts = []
    for key in diag_keys:
        val = _find(machine_def, key)
        if val is None:
            val = _find(extruder_def, key)
        if val is not None:
            parts.append(f"{key}={val}")
    logger.info(f"Definition diagnostics: {', '.join(parts)}")


def populate_missing_defaults(node: Any, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """Add default_value where only value exists in definition data."""
    updated: list[tuple[str, ...]] = []
    if isinstance(node, dict):
        if "value" in node and "default_value" not in node:
            node["default_value"] = node["value"]
            updated.append(path)
        for key, value in node.items():
            updated.extend(populate_missing_defaults(value, path + (str(key),)))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            updated.extend(populate_missing_defaults(item, path + (str(index),)))
    return updated


def ensure_command_line_settings_block(data: dict) -> None:
    """Ensure the command_line_settings block exists in definition data."""
    if not isinstance(data, dict):
        return

    command_section = data.setdefault(
        "command_line_settings",
        {
            "label": "Command Line Settings",
            "description": "Settings which are only used if CuraEngine isn't called from the Cura frontend.",
            "type": "category",
            "enabled": True,
            "children": {},
        },
    )

    if not isinstance(command_section, dict):
        return

    command_section["enabled"] = True
    children = command_section.setdefault("children", {})
    if not isinstance(children, dict):
        children = {}
        command_section["children"] = children

    center_object = children.setdefault(
        "center_object",
        {
            "description": "Whether to center the object on the middle of the build platform (0,0).",
            "type": "bool",
            "label": "Center Object",
            "default_value": True,
            "enabled": True,
        },
    )

    if isinstance(center_object, dict):
        center_object["enabled"] = True
        center_object.setdefault("default_value", True)


def _strip_expression_fields(data: Any) -> None:
    """
    Strip expression fields that CuraEngine evaluates at runtime.
    
    We already resolved expressions and baked results into default_value,
    so resolve/enabled/min/max expressions are redundant.  Removing them
    avoids CuraEngine 5.6 choking on Cura 5.9 expression syntax.
    """
    STRIP_KEYS = {"resolve", "enabled", "minimum_value", "maximum_value",
                  "minimum_value_warning", "maximum_value_warning"}

    if isinstance(data, dict):
        for key, value in list(data.items()):
            if isinstance(value, dict):
                for sk in STRIP_KEYS:
                    if sk in value:
                        v = value[sk]
                        # Only strip expression strings (=...), keep literal bools/numbers
                        if isinstance(v, str) and v.strip().startswith("="):
                            del value[sk]
                _strip_expression_fields(value)
            elif isinstance(value, list):
                for item in value:
                    _strip_expression_fields(item)
    elif isinstance(data, list):
        for item in data:
            _strip_expression_fields(item)


def _strip_display_fields(data: Any) -> None:
    """
    Strip display-only fields that CuraEngine doesn't use for slicing.
    Descriptions (HTML from SettingsGuide2) are typically ~80% of definition size.
    """
    DISPLAY_KEYS = {"description", "warning_description", "error_description"}

    if isinstance(data, dict):
        for key in list(data.keys()):
            if key in DISPLAY_KEYS:
                del data[key]
            elif isinstance(data[key], dict):
                _strip_display_fields(data[key])
            elif isinstance(data[key], list):
                for item in data[key]:
                    _strip_display_fields(item)
    elif isinstance(data, list):
        for item in data:
            _strip_display_fields(item)


def remove_value_expressions(data: Any) -> None:
    """
    Remove 'value' fields from settings so command-line parameters can override them.
    Converts 'value' expressions into 'default_value' (if default_value doesn't exist).
    """
    if isinstance(data, dict):
        for key, value in list(data.items()):
            if isinstance(value, dict):
                if 'value' in value and 'default_value' in value:
                    del value['value']
                elif 'value' in value and 'default_value' not in value:
                    value['default_value'] = value['value']
                    del value['value']
                remove_value_expressions(value)
            elif isinstance(value, list):
                for item in value:
                    remove_value_expressions(item)
    elif isinstance(data, list):
        for item in data:
            remove_value_expressions(item)


def parse_global_cfg(global_cfg_path: Optional[Path]) -> dict[str, str]:
    """
    Parse a .global.cfg file to extract metadata like custom machine name.
    
    Returns dict with keys like 'name', 'id', etc.
    """
    result = {}
    if global_cfg_path is None or not global_cfg_path.exists():
        return result
    
    try:
        config = configparser.ConfigParser()
        config.read(global_cfg_path, encoding="utf-8")
        
        if config.has_section("general"):
            if config.has_option("general", "name"):
                result["name"] = config.get("general", "name")
            if config.has_option("general", "id"):
                result["id"] = config.get("general", "id")
    except Exception as e:
        logger.warning(f"Could not parse global.cfg: {e}")
    
    return result


def process_3mf_to_definitions(
    machine_json_path: Path,
    extruder_json_path: Path,
    machine_cfg_path: Optional[Path],
    extruder_cfg_path: Optional[Path],
    additional_values: dict[str, Any],
    machine_settings_cfg_path: Optional[Path] = None,
    extruder_settings_cfg_path: Optional[Path] = None,
    global_cfg_path: Optional[Path] = None,
) -> tuple[dict, dict]:
    """
    Process 3MF files and create flattened machine and extruder definitions.
    
    Args:
        machine_json_path: Path to machine .def.json [REQUIRED]
        extruder_json_path: Path to extruder .def.json [REQUIRED]
        machine_cfg_path: Path to machine quality_changes .inst.cfg [optional]
        extruder_cfg_path: Path to extruder quality_changes .inst.cfg [optional]
        additional_values: Additional values to apply (like nozzle_size)
        machine_settings_cfg_path: Path to machine definition_changes .inst.cfg [optional]
                                   Contains overrides like machine_start_gcode, machine_end_gcode
        extruder_settings_cfg_path: Path to extruder definition_changes .inst.cfg [optional]
                                    Contains overrides like machine_extruder_start_code
        global_cfg_path: Path to .global.cfg [optional] - contains custom machine name
    
    Returns (machine_definition, extruder_definition)
    """
    # Load JSON definitions from 3MF
    with open(machine_json_path, "r", encoding="utf-8") as f:
        machine_def = json.load(f)
    with open(extruder_json_path, "r", encoding="utf-8") as f:
        extruder_def = json.load(f)
    
    # Parse global.cfg for custom machine name
    if global_cfg_path:
        global_metadata = parse_global_cfg(global_cfg_path)
        if global_metadata.get("name"):
            custom_machine_name = global_metadata["name"]
            logger.info(f"Found custom machine name in global.cfg: {custom_machine_name}")
            # Update the machine definition name
            machine_def["name"] = custom_machine_name
    
    # Load definition_changes CFG files (machine settings like start/end gcode, dimensions)
    # These override the base definition defaults and are VERY important
    machine_settings_values = {}
    if machine_settings_cfg_path and machine_settings_cfg_path.exists():
        machine_settings_values = parse_inst_cfg(machine_settings_cfg_path)
        logger.info(f"Loaded {len(machine_settings_values)} machine settings from definition_changes:")
        for key in machine_settings_values:
            logger.info(f"  - {key}")
    
    extruder_settings_values = {}
    if extruder_settings_cfg_path and extruder_settings_cfg_path.exists():
        extruder_settings_values = parse_inst_cfg(extruder_settings_cfg_path)
        logger.info(f"Loaded {len(extruder_settings_values)} extruder settings from definition_changes:")
        for key in extruder_settings_values:
            logger.info(f"  - {key}")
    
    # Create a copy for parameter collection
    merged_data = {}
    merged_data.update(json.loads(json.dumps(machine_def)))
    _merge_dictionaries(merged_data, json.loads(json.dumps(extruder_def)))
    
    # Collect all parameters
    parameters = _collect_parameters(merged_data)
    
    # Load quality_changes CFG values (user's print quality customizations)
    machine_cfg_values = parse_inst_cfg(machine_cfg_path) if machine_cfg_path else {}
    extruder_cfg_values = parse_inst_cfg(extruder_cfg_path) if extruder_cfg_path else {}
    
    # Merge all CFG values in priority order (lowest to highest):
    # 1. quality_changes (user's print customizations)
    # 2. definition_changes (machine settings like start/end gcode)
    # 3. additional_values - highest priority
    cfg_values = {}
    cfg_values.update(machine_cfg_values)
    cfg_values.update(extruder_cfg_values)
    cfg_values.update(machine_settings_values)
    cfg_values.update(extruder_settings_values)
    cfg_values.update(additional_values)
    
    # Update parameters with CFG values
    for param_name, value in cfg_values.items():
        if param_name in parameters:
            parameters[param_name]['value'] = value
        else:
            parameters[param_name] = {'value': value}
    
    # Resolve all expressions
    _resolve_all_expressions(parameters, additional_values)
    
    # Build flattened config
    flattened_config = {}
    for param_name, param_data in parameters.items():
        if 'default_value' in param_data:
            flattened_config[param_name] = {'default_value': param_data['default_value']}
    
    # Apply flattened config back to definitions
    _recursive_update_definitions(machine_def, flattened_config)
    _recursive_update_definitions(extruder_def, flattened_config)
    
    # Also directly inject definition_changes values for settings that might not exist in parameters
    # This is important for settings like machine_start_gcode that need string values preserved
    for setting_name, setting_value in machine_settings_values.items():
        inject_setting_override(machine_def, setting_name, setting_value)
    
    for setting_name, setting_value in extruder_settings_values.items():
        # Try to inject into extruder definition first, then machine
        if not inject_setting_override(extruder_def, setting_name, setting_value):
            inject_setting_override(machine_def, setting_name, setting_value)
    
    # Flatten structures
    _flatten_parameters(machine_def)
    _flatten_parameters(extruder_def)
    
    # Remove 'value' expressions
    remove_value_expressions(machine_def)
    remove_value_expressions(extruder_def)
    
    # Strip resolve/enabled/validation expressions that CuraEngine 5.6 may not
    # handle correctly from Cura 5.9 definitions (we already resolved everything
    # we could and baked it into default_value, so these are redundant)
    _strip_expression_fields(machine_def)
    _strip_expression_fields(extruder_def)
    
    # Strip fields CuraEngine doesn't need - descriptions alone are ~80% of the
    # JSON size (HTML with embedded images from SettingsGuide2 plugin)
    _strip_display_fields(machine_def)
    _strip_display_fields(extruder_def)
    
    # Ensure command line settings block exists
    ensure_command_line_settings_block(machine_def)
    ensure_command_line_settings_block(extruder_def)
    
    # Populate missing defaults
    populate_missing_defaults(machine_def)
    populate_missing_defaults(extruder_def)
    
    return machine_def, extruder_def


def _merge_dictionaries(a: dict, b: dict) -> dict:
    """Deep merge two dictionaries."""
    for key, value in b.items():
        if key in a:
            if isinstance(a[key], dict) and isinstance(value, dict):
                _merge_dictionaries(a[key], value)
        else:
            a[key] = value
    return a


def _collect_parameters(obj: Any) -> dict:
    """Recursively collect all parameters with default_value or value."""
    parameters = {}
    def _collect(o):
        if isinstance(o, dict):
            for key, value in o.items():
                if isinstance(value, dict):
                    if ('default_value' in value or 'value' in value) and key not in parameters:
                        parameters[key] = value
                    _collect(value)
                elif isinstance(value, list):
                    for item in value:
                        _collect(item)
        elif isinstance(o, list):
            for item in o:
                _collect(item)
    _collect(obj)
    return parameters


def _flatten_parameters(obj: Any, parent: Any = None, parent_key: Any = None) -> None:
    """Flatten the hierarchical structure by removing non-category children."""
    if isinstance(obj, dict):
        if "children" in obj and isinstance(obj["children"], dict):
            node_type = obj.get("type", None)
            if node_type != "category":
                children_dict = obj["children"]
                del obj["children"]
                if parent is not None and parent_key is not None:
                    for ckey, cval in children_dict.items():
                        parent[ckey] = cval
                        _flatten_parameters(cval, parent, ckey)
                else:
                    for ckey, cval in children_dict.items():
                        obj[ckey] = cval
                        _flatten_parameters(cval, obj, ckey)
            else:
                for ckey, cval in list(obj["children"].items()):
                    _flatten_parameters(cval, obj["children"], ckey)
        
        for key, value in list(obj.items()):
            if isinstance(value, dict):
                _flatten_parameters(value, obj, key)
            elif isinstance(value, list):
                for idx, item in enumerate(value):
                    _flatten_parameters(item, value, idx)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _flatten_parameters(item, obj, idx)


def _resolve_all_expressions(parameters: dict, additional_values: dict) -> None:
    """Resolve all expressions in parameters to concrete values."""
    values = {}
    
    for param_name, param_data in parameters.items():
        if 'default_value' in param_data:
            values[param_name] = convert_value_to_type(param_data['default_value'])
    
    values.update(additional_values)
    
    unresolved = True
    max_iterations = 10
    iteration = 0
    
    while unresolved and iteration < max_iterations:
        unresolved = False
        for param_name, param_data in parameters.items():
            if 'value' in param_data:
                value_field = param_data['value']
                if isinstance(value_field, str) and value_field.strip().startswith('='):
                    expr = value_field.strip()[1:]
                    expr = preprocess_cura_expression(expr, values)
                    try:
                        result = safe_eval_expression(expr, values)
                        param_data['default_value'] = result
                        del param_data['value']
                        values[param_name] = result
                    except UndefinedVariableError:
                        unresolved = True
                    except Exception as e:
                        logger.warning(f"Error evaluating expression '{expr}' for '{param_name}': {e}")
                else:
                    converted_value = convert_value_to_type(value_field)
                    param_data['default_value'] = converted_value
                    del param_data['value']
                    values[param_name] = converted_value
            else:
                if 'default_value' in param_data and param_name not in values:
                    values[param_name] = convert_value_to_type(param_data['default_value'])
        iteration += 1
    
    if unresolved:
        logger.warning("Some expressions could not be resolved after maximum iterations")
    
    # Replace placeholders in string values
    for param_name, param_data in parameters.items():
        if 'default_value' in param_data and isinstance(param_data['default_value'], str):
            default_value = param_data['default_value']
            placeholders = re.findall(r'\{([^}]+)\}', default_value)
            for placeholder in placeholders:
                try:
                    expr = preprocess_cura_expression(placeholder, values)
                    result = safe_eval_expression(expr, values)
                    replacement = str(result)
                    default_value = default_value.replace(f'{{{placeholder}}}', replacement)
                except Exception as e:
                    logger.warning(f"Could not evaluate placeholder '{placeholder}' in '{param_name}': {e}")
            param_data['default_value'] = default_value
    
    # Final type conversion
    for param_name, param_data in parameters.items():
        if 'default_value' in param_data:
            param_data['default_value'] = convert_value_to_type(param_data['default_value'])


def _recursive_update_definitions(data: Any, updates: dict) -> None:
    """Apply flattened config updates to definition data."""
    if isinstance(data, dict):
        for key, value in data.items():
            if key in updates and isinstance(value, dict) and 'default_value' in value:
                value['default_value'] = updates[key]['default_value']
            _recursive_update_definitions(value, updates)
    elif isinstance(data, list):
        for item in data:
            _recursive_update_definitions(item, updates)

