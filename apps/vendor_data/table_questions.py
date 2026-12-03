import ast
import json
import re
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from django.core.exceptions import ValidationError


MAX_TABLE_COLUMNS = 30
MAX_TABLE_ROWS = 100
MAX_DYNAMIC_ROWS = 100
MAX_CELL_TEXT = 2000
CELL_TYPES = {"label", "input", "calculated"}
INPUT_TYPES = {"short_text", "number", "decimal", "date", "yes_no", "dropdown"}
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_CELL_REF_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z]{1,3}[1-9][0-9]*)(?![A-Za-z0-9_])", re.I)
_RANGE_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z]{1,3}[1-9][0-9]*):([A-Z]{1,3}[1-9][0-9]*)(?![A-Za-z0-9_])", re.I)


def _invalid(message):
    raise ValidationError(message)


def _as_object(value, label):
    if not isinstance(value, dict):
        _invalid(f"{label} must be an object.")
    return value


def _as_id(value, label):
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        _invalid(f"{label} has an invalid identifier.")
    return value


def normalize_table_configuration(raw):
    """Validate and return a compact, canonical admin-authored table config."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            _invalid("Enter a valid table configuration.")
    raw = _as_object(raw, "Table configuration")

    title = raw.get("title", "")
    if not isinstance(title, str) or len(title) > 150:
        _invalid("The table title must be 150 characters or fewer.")

    columns = raw.get("columns")
    rows = raw.get("rows")
    if not isinstance(columns, list) or not 1 <= len(columns) <= MAX_TABLE_COLUMNS:
        _invalid(f"A table must have between 1 and {MAX_TABLE_COLUMNS} columns.")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_TABLE_ROWS:
        _invalid(f"A table must have between 1 and {MAX_TABLE_ROWS} rows.")

    identifiers = set()
    normalized_columns = []
    for index, raw_column in enumerate(columns, 1):
        column = _as_object(raw_column, f"Column {index}")
        column_id = _as_id(column.get("id"), f"Column {index}")
        if column_id in identifiers:
            _invalid("Table column identifiers must be unique.")
        identifiers.add(column_id)
        label = column.get("label", "")
        if not isinstance(label, str) or not label.strip() or len(label) > 120:
            _invalid(f"Column {index} needs a heading of 1 to 120 characters.")
        normalized_columns.append({"id": column_id, "label": label.strip()})

    normalized_rows = []
    for row_index, raw_row in enumerate(rows, 1):
        row = _as_object(raw_row, f"Row {row_index}")
        row_id = _as_id(row.get("id"), f"Row {row_index}")
        if row_id in identifiers:
            _invalid("Table row, column, and cell identifiers must be unique.")
        identifiers.add(row_id)
        cells = row.get("cells")
        if not isinstance(cells, list) or len(cells) != len(normalized_columns):
            _invalid(f"Row {row_index} must have one cell for each column.")

        normalized_cells = []
        for column_index, raw_cell in enumerate(cells, 1):
            cell = _as_object(raw_cell, f"Row {row_index}, column {column_index}")
            cell_id = _as_id(cell.get("id"), f"Row {row_index}, column {column_index}")
            if cell_id in identifiers:
                _invalid("Table row, column, and cell identifiers must be unique.")
            identifiers.add(cell_id)

            cell_type = cell.get("type")
            if cell_type not in CELL_TYPES:
                _invalid(f"Row {row_index}, column {column_index} has an invalid cell type.")
            value = cell.get("value", "")
            if not isinstance(value, str) or len(value) > MAX_CELL_TEXT:
                _invalid(f"Row {row_index}, column {column_index} text is too long.")

            normalized_cell = {"id": cell_id, "type": cell_type, "value": value}
            if cell_type == "input":
                input_type = cell.get("input_type", "short_text")
                if input_type not in INPUT_TYPES:
                    _invalid(f"Row {row_index}, column {column_index} has an invalid input type.")
                required = cell.get("required", False)
                if not isinstance(required, bool):
                    _invalid(f"Row {row_index}, column {column_index} required must be true or false.")
                normalized_cell.update(input_type=input_type, required=required)
                if input_type == "dropdown":
                    choices = cell.get("choices", [])
                    if not isinstance(choices, list) or not 1 <= len(choices) <= 100:
                        _invalid(f"Row {row_index}, column {column_index} needs at least one dropdown choice.")
                    if any(not isinstance(choice, str) or not choice.strip() or len(choice) > 120 for choice in choices):
                        _invalid(f"Dropdown choices in row {row_index}, column {column_index} must be non-empty text up to 120 characters.")
                    choices = [choice.strip() for choice in choices]
                    if len(set(choices)) != len(choices):
                        _invalid(f"Dropdown choices in row {row_index}, column {column_index} must be unique.")
                    normalized_cell["choices"] = choices
            elif cell_type == "calculated":
                formula = cell.get("formula", "")
                if not isinstance(formula, str) or not formula.strip() or len(formula) > 250:
                    _invalid(f"Calculated cell in row {row_index}, column {column_index} needs a formula.")
                normalized_cell["formula"] = formula.strip()
            normalized_cells.append(normalized_cell)
        normalized_rows.append({"id": row_id, "cells": normalized_cells})

    allow_add_rows = raw.get("allow_add_rows", False)
    allow_remove_rows = raw.get("allow_remove_rows", False)
    if not isinstance(allow_add_rows, bool) or not isinstance(allow_remove_rows, bool):
        _invalid("Dynamic row settings must be true or false.")
    if allow_remove_rows and not allow_add_rows:
        _invalid("Vendor row removal can only be enabled when vendors can add rows.")

    configuration = {
        "title": title.strip(),
        "allow_add_rows": allow_add_rows,
        "allow_remove_rows": allow_remove_rows,
        "columns": normalized_columns,
        "rows": normalized_rows,
    }
    _validate_formula_references(configuration)
    return configuration


def _column_number(letters):
    number = 0
    for character in letters.upper():
        number = number * 26 + (ord(character) - ord("A") + 1)
    return number - 1


def _cell_position(reference):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]*)", reference.upper())
    if not match:
        _invalid(f"Invalid spreadsheet cell reference: {reference}.")
    return int(match.group(2)) - 1, _column_number(match.group(1))


def _expand_ranges(expression):
    def expand(match):
        start_row, start_column = _cell_position(match.group(1))
        end_row, end_column = _cell_position(match.group(2))
        if end_row < start_row or end_column < start_column:
            _invalid("Formula ranges must run from top-left to bottom-right.")
        if (end_row - start_row + 1) * (end_column - start_column + 1) > MAX_TABLE_ROWS * MAX_TABLE_COLUMNS:
            _invalid("Formula range is too large.")
        references = []
        for row_index in range(start_row, end_row + 1):
            for column_index in range(start_column, end_column + 1):
                references.append(f"{_column_letters(column_index)}{row_index + 1}")
        return "SUM(" + ",".join(references) + ")"

    return _RANGE_RE.sub(expand, expression)


def _column_letters(index):
    output = ""
    value = index + 1
    while value:
        value, remainder = divmod(value - 1, 26)
        output = chr(ord("A") + remainder) + output
    return output


def _evaluate_formula(formula, resolve_reference):
    """Evaluate a small arithmetic grammar with cell references and SUM only."""
    expression = formula.strip()
    if expression.startswith("="):
        expression = expression[1:].strip()
    expression = _expand_ranges(expression)
    references = {}

    def replace_reference(match):
        reference = match.group(1).upper()
        name = f"_CELL_{len(references)}"
        references[name] = resolve_reference(reference)
        return name

    expression = _CELL_REF_RE.sub(replace_reference, expression)
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError):
        _invalid("Use a valid formula such as =SUM(B1:B3) or =B1+B2.")

    def evaluate(node):
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return Decimal(str(node.value))
        if isinstance(node, ast.Name) and node.id in references:
            return references[node.id]
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, right = evaluate(node.left), evaluate(node.right)
            try:
                if isinstance(node.op, ast.Add):
                    return left + right
                if isinstance(node.op, ast.Sub):
                    return left - right
                if isinstance(node.op, ast.Mult):
                    return left * right
                return left / right
            except (ArithmeticError, InvalidOperation):
                _invalid("The formula cannot be calculated (check for division by zero).")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = evaluate(node.operand)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.upper() == "SUM" and not node.keywords:
            return sum((evaluate(argument) for argument in node.args), Decimal(0))
        _invalid("Formulas support numeric values, +, -, *, /, and SUM only.")

    return evaluate(tree)


def _validate_formula_references(configuration):
    row_count = len(configuration["rows"])
    column_count = len(configuration["columns"])
    for row_index, row in enumerate(configuration["rows"]):
        for column_index, cell in enumerate(row["cells"]):
            if cell["type"] != "calculated":
                continue

            def validate_reference(reference):
                ref_row, ref_column = _cell_position(reference)
                if ref_row >= row_count or ref_column >= column_count:
                    _invalid(f"Formula reference {reference} is outside the configured table.")
                if (ref_row, ref_column) == (row_index, column_index):
                    _invalid("A calculated cell cannot refer to itself.")
                return Decimal(0)

            _evaluate_formula(cell["formula"], validate_reference)


def _normalize_input(cell, value, label):
    if value in (None, ""):
        return ""
    if cell["input_type"] in {"short_text"}:
        if not isinstance(value, str) or len(value) > MAX_CELL_TEXT:
            _invalid(f"{label} must be text up to {MAX_CELL_TEXT} characters.")
        return value
    if cell["input_type"] in {"number", "decimal"}:
        if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
            _invalid(f"{label} must be numeric.")
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            _invalid(f"{label} must be numeric.")
        if not number.is_finite():
            _invalid(f"{label} must be a finite number.")
        if cell["input_type"] == "number" and number != number.to_integral_value():
            _invalid(f"{label} must be a whole number.")
        return format(number, "f")
    if cell["input_type"] == "date":
        if not isinstance(value, str):
            _invalid(f"{label} must be a date.")
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            _invalid(f"{label} must be a valid date.")
    if cell["input_type"] == "yes_no":
        if value is True or (isinstance(value, str) and value.strip().lower() in {"yes", "true", "1"}):
            return "true"
        if value is False or (isinstance(value, str) and value.strip().lower() in {"no", "false", "0"}):
            return "false"
        _invalid(f"{label} must be Yes or No.")
    if cell["input_type"] == "dropdown":
        if not isinstance(value, str) or value not in cell["choices"]:
            _invalid(f"{label} must match one of the configured options.")
        return value
    _invalid(f"{label} has an unsupported input type.")


def _previous_dynamic_ids(previous):
    if not isinstance(previous, dict) or not isinstance(previous.get("rows"), list):
        return set()
    return {
        row.get("id") for row in previous["rows"]
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].startswith("dyn_")
    }


def validate_table_response(configuration, submitted, previous=None, require_required=False):
    """Validate vendor data using only the assignment's snapshotted config."""
    configuration = normalize_table_configuration(configuration)
    if submitted in (None, "", {}):
        submitted = {"rows": []}
    submitted = _as_object(submitted, "Table answer")
    if set(submitted) != {"rows"} or not isinstance(submitted["rows"], list):
        _invalid("The table answer has an invalid structure.")

    config_rows = {row["id"]: row for row in configuration["rows"]}
    row_lookup = {row["id"]: row for row in configuration["rows"]}
    dynamic_template = configuration["rows"][-1]
    normalized = []
    seen = set()
    for entry in submitted["rows"]:
        entry = _as_object(entry, "Table answer row")
        if not set(entry).issubset({"id", "values", "template_row_id"}):
            _invalid("The table answer contains an unexpected row property.")
        row_id = entry.get("id")
        if not isinstance(row_id, str) or row_id in seen:
            _invalid("Table answer row identifiers must be unique.")
        seen.add(row_id)
        is_dynamic = row_id not in config_rows
        if is_dynamic:
            if not configuration["allow_add_rows"]:
                _invalid("Additional rows are not allowed for this table.")
            if not row_id.startswith("dyn_"):
                _invalid("The table answer contains an unknown row.")
            try:
                uuid.UUID(row_id[4:])
            except (ValueError, AttributeError):
                _invalid("An added row has an invalid identifier.")
            if entry.get("template_row_id") != dynamic_template["id"]:
                _invalid("An added row does not match the configured row structure.")
            row_config = dynamic_template
        else:
            if "template_row_id" in entry:
                _invalid("Configured rows cannot change their row structure.")
            row_config = row_lookup[row_id]

        values = entry.get("values")
        if not isinstance(values, dict):
            _invalid("Each table row must contain a values object.")
        column_ids = {column["id"] for column in configuration["columns"]}
        if not set(values).issubset(column_ids):
            _invalid("The table answer contains an unknown column identifier.")

        output_values = {}
        for column_index, column in enumerate(configuration["columns"]):
            cell = row_config["cells"][column_index]
            column_id = column["id"]
            if column_id not in values:
                if require_required and cell["type"] == "input" and cell.get("required"):
                    _invalid(f"{column['label']} is required in row {len(normalized) + 1}.")
                continue
            if cell["type"] != "input":
                _invalid("Fixed-label and calculated cells cannot be edited by vendors.")
            value = _normalize_input(cell, values[column_id], column["label"])
            if value != "":
                output_values[column_id] = value
            if require_required and cell.get("required") and value == "":
                _invalid(f"{column['label']} is required in row {len(normalized) + 1}.")
        normalized.append({
            "id": row_id,
            **({"template_row_id": dynamic_template["id"]} if is_dynamic else {}),
            "values": output_values,
        })

    dynamic_count = sum(1 for row in normalized if row["id"] not in config_rows)
    if dynamic_count > MAX_DYNAMIC_ROWS:
        _invalid(f"A maximum of {MAX_DYNAMIC_ROWS} additional rows is allowed.")
    if configuration["rows"] and submitted["rows"]:
        missing_rows = set(config_rows) - seen
        if missing_rows:
            _invalid("Preconfigured table rows cannot be removed.")
    if not configuration["allow_remove_rows"] and not _previous_dynamic_ids(previous).issubset(seen):
        _invalid("Previously added rows cannot be removed from this table.")

    has_values = any(row["values"] for row in normalized)
    if not normalized or (not has_values and not dynamic_count and not require_required):
        if require_required:
            required_cells = any(
                cell.get("required")
                for row in configuration["rows"]
                for cell in row["cells"]
                if cell["type"] == "input"
            )
            if required_cells:
                _invalid("Complete all required table cells before submitting.")
        return {"rows": []}
    return {"rows": normalized}


def _decimal_input(value, label):
    if value in (None, ""):
        return Decimal(0)
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        _invalid(f"Formula value for {label} is not numeric.")
    if not parsed.is_finite():
        _invalid(f"Formula value for {label} is not finite.")
    return parsed


def calculate_table_values(configuration, answer):
    """Return calculated cell strings keyed by (row id, column id)."""
    configuration = normalize_table_configuration(configuration)
    answer_rows = answer.get("rows", []) if isinstance(answer, dict) else []
    response_by_id = {
        row["id"]: row for row in answer_rows
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    row_specs = [(row["id"], row) for row in configuration["rows"]]
    dynamic_template = configuration["rows"][-1]
    for answer_row in answer_rows:
        if isinstance(answer_row, dict) and answer_row.get("id", "").startswith("dyn_"):
            row_specs.append((answer_row["id"], dynamic_template))

    positions = {}
    for row_index, (_, row_config) in enumerate(row_specs):
        for column_index, cell in enumerate(row_config["cells"]):
            positions[(row_index, column_index)] = cell
    resolving = set()
    calculated = {}

    def resolve_position(row_index, column_index):
        if row_index < 0 or column_index < 0 or (row_index, column_index) not in positions:
            _invalid("A formula references a cell outside the table.")
        marker = (row_index, column_index)
        cell = positions[marker]
        row_id, row_config = row_specs[row_index]
        column_id = configuration["columns"][column_index]["id"]
        response_row = response_by_id.get(row_id, {})
        values = response_row.get("values", {}) if isinstance(response_row.get("values", {}), dict) else {}
        if cell["type"] == "label":
            _invalid("Formulas may only reference numeric input or calculated cells.")
        if cell["type"] == "input":
            return _decimal_input(values.get(column_id), f"{row_id}.{column_id}")
        if marker in calculated:
            return calculated[marker]
        if marker in resolving:
            _invalid("The table contains a circular formula.")
        resolving.add(marker)

        def resolve_reference(reference):
            ref_row, ref_column = _cell_position(reference)
            return resolve_position(ref_row, ref_column)

        result = _evaluate_formula(cell["formula"], resolve_reference)
        resolving.remove(marker)
        calculated[marker] = result
        return result

    result = {}
    for row_index, (row_id, row_config) in enumerate(row_specs):
        for column_index, cell in enumerate(row_config["cells"]):
            if cell["type"] == "calculated":
                value = resolve_position(row_index, column_index)
                result[(row_id, configuration["columns"][column_index]["id"])] = format(value.normalize(), "f")
    return result


def build_table_presentation(configuration, answer):
    """Build safe, template-ready rows using the snapshotted config and answer."""
    configuration = normalize_table_configuration(configuration)
    try:
        normalized_answer = validate_table_response(configuration, answer or {"rows": []})
    except ValidationError:
        normalized_answer = {"rows": []}
    answer_by_id = {row["id"]: row for row in normalized_answer["rows"]}
    row_specs = [(row["id"], row, False) for row in configuration["rows"]]
    dynamic_template = configuration["rows"][-1]
    for row in normalized_answer["rows"]:
        if row["id"] not in {item[0] for item in row_specs}:
            row_specs.append((row["id"], dynamic_template, True))

    calculated_values = calculate_table_values(configuration, normalized_answer)
    output_rows = []
    for row_id, row_config, is_dynamic in row_specs:
        stored_row = answer_by_id.get(row_id, {})
        stored_values = stored_row.get("values", {})
        cells = []
        for column, cell in zip(configuration["columns"], row_config["cells"]):
            value = stored_values.get(column["id"], "")
            if cell["type"] == "calculated":
                value = calculated_values.get((row_id, column["id"]), "")
            cells.append({
                **cell,
                "column_id": column["id"],
                "answer": value,
            })
        output_rows.append({
            "id": row_id,
            "dynamic": is_dynamic,
            "template_row_id": dynamic_template["id"] if is_dynamic else "",
            "cells": cells,
        })

    return {
        "title": configuration["title"],
        "columns": configuration["columns"],
        "rows": output_rows,
        "allow_add_rows": configuration["allow_add_rows"],
        "allow_remove_rows": configuration["allow_remove_rows"],
        "template_row_id": dynamic_template["id"],
    }
