import json
import re
from pathlib import Path
from copy import deepcopy


def extract_plan_summary(content: str) -> dict:
    match = re.search(
        r"Plan:\s+(\d+)\s+to add,\s+(\d+)\s+to change,\s+(\d+)\s+to destroy",
        content
    )
    if match:
        return {
            "add": int(match.group(1)),
            "change": int(match.group(2)),
            "destroy": int(match.group(3))
        }
    return {"add": 0, "change": 0, "destroy": 0}


def map_action(raw_action: str) -> str:
    raw = raw_action.lower()
    if "update" in raw or "changed" in raw or "replace" in raw or "read during apply" in raw:
        return "change"
    if "create" in raw or "add" in raw:
        return "add"
    if "destroy" in raw:
        return "destroy"
    return "unknown"


def classify_resource(resource_name: str) -> str:
    name = resource_name.lower()
    if "aws_route_table" in name or ".private-rt" in name or ".public-rt" in name:
        return "route_changes"
    if "aws_security_group" in name:
        return "security_group_changes"
    return "other_changes"


def normalize_value(value):
    if isinstance(value, list):
        return sorted(normalize_value(v) for v in value)
    if isinstance(value, dict):
        return {k: normalize_value(v) for k, v in sorted(value.items())}
    return value


def canonicalize(obj) -> str:
    return json.dumps(normalize_value(obj), sort_keys=True)


def parse_scalar(value: str):
    value = value.strip().rstrip(",")

    if value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    if value == "true":
        return True
    if value == "false":
        return False
    if value == "null":
        return None

    try:
        return int(value)
    except ValueError:
        pass

    return value


def split_resource_blocks(content: str):
    pattern = re.compile(r'^\s*#\s+(.+?)\s+will be\s+(.+?)$', re.MULTILINE)
    matches = list(pattern.finditer(content))
    blocks = []

    for i, match in enumerate(matches):
        start = match.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(content)

        resource = match.group(1).strip()
        raw_action = match.group(2).strip()

        blocks.append({
            "resource": resource,
            "raw_action": raw_action,
            "action": map_action(raw_action),
            "category": classify_resource(resource),
            "block_text": content[start:end]
        })

    return blocks


def extract_signed_objects_from_list(block_text: str, list_name: str):
    """
    Extracts objects like:
      - { ... }
      + { ... }
    from a list assignment such as:
      ~ route = [
      ~ egress = [
      ~ ingress = [
    """
    lines = block_text.splitlines()

    in_target_list = False
    bracket_depth = 0
    objects = []
    i = 0

    while i < len(lines):
        line = lines[i]

        if not in_target_list:
            if re.search(rf'^\s*[~+-]?\s*{re.escape(list_name)}\s*=\s*\[', line):
                in_target_list = True
                bracket_depth = line.count("[") - line.count("]")
            i += 1
            continue

        bracket_depth += line.count("[") - line.count("]")

        stripped = line.lstrip()
        if stripped.startswith("- {") or stripped.startswith("+ {"):
            sign = stripped[0]
            obj_lines = [line]
            brace_depth = line.count("{") - line.count("}")
            i += 1

            while i < len(lines) and brace_depth > 0:
                obj_lines.append(lines[i])
                brace_depth += lines[i].count("{") - lines[i].count("}")
                i += 1

            objects.append((sign, obj_lines))
            continue

        if bracket_depth <= 0:
            in_target_list = False

        i += 1

    return objects


def parse_signed_object(obj_lines, sign: str, section_type: str = None):
    """
    Parses a Terraform plan object block line by line.
    Handles:
      - scalar attrs
      - nested list attrs like cidr_blocks = [ ... ]
    """
    result = {}
    if section_type:
        result["type"] = section_type

    i = 0
    while i < len(obj_lines):
        line = obj_lines[i].rstrip()
        stripped = line.lstrip()

        attr_match = re.match(rf'^{re.escape(sign)}\s+([A-Za-z0-9_]+)\s*=\s*(.+?)\s*$', stripped)
        if not attr_match:
            i += 1
            continue

        key = attr_match.group(1)
        value = attr_match.group(2).rstrip(",")

        if value == "[":
            list_values = []
            i += 1
            while i < len(obj_lines):
                inner = obj_lines[i].lstrip()
                if inner == "]" or inner == f"{sign} ]" or inner.startswith("]"):
                    break

                item_match = re.match(rf'^{re.escape(sign)}\s+(.+?)\s*,?\s*$', inner)
                if item_match:
                    list_values.append(parse_scalar(item_match.group(1)))

                i += 1

            result[key] = list_values
        else:
            result[key] = parse_scalar(value)

        i += 1

    return result


def extract_route_changes_raw(block_text: str):
    removed = []
    added = []

    for sign, obj_lines in extract_signed_objects_from_list(block_text, "route"):
        parsed = parse_signed_object(obj_lines, sign)
        if parsed:
            if sign == "-":
                removed.append(parsed)
            elif sign == "+":
                added.append(parsed)

    return {"removed_routes": removed, "added_routes": added}


def extract_sg_section_raw(block_text: str, section_name: str):
    removed = []
    added = []

    for sign, obj_lines in extract_signed_objects_from_list(block_text, section_name):
        parsed = parse_signed_object(obj_lines, sign, section_type=section_name)
        if parsed:
            if sign == "-":
                removed.append(parsed)
            elif sign == "+":
                added.append(parsed)

    return {"removed": removed, "added": added}


def extract_security_group_changes_raw(block_text: str):
    return {
        "ingress": extract_sg_section_raw(block_text, "ingress"),
        "egress": extract_sg_section_raw(block_text, "egress")
    }


def route_identity(route: dict):
    if "cidr_block" in route:
        return ("cidr_block", route["cidr_block"])
    if "ipv6_cidr_block" in route:
        return ("ipv6_cidr_block", route["ipv6_cidr_block"])
    if "destination_prefix_list_id" in route:
        return ("destination_prefix_list_id", route["destination_prefix_list_id"])
    return ("full", canonicalize(route))


def sg_rule_identity(rule: dict):
    """
    Identity deliberately ignores description so description-only edits
    show up as modified, not remove+add.
    """
    identity_keys = ["type", "protocol", "from_port", "to_port", "self"]
    network_keys = ["cidr_blocks", "ipv6_cidr_blocks", "prefix_list_ids", "security_groups"]

    base = {}
    for key in identity_keys:
        if key in rule:
            base[key] = normalize_value(rule[key])

    for key in network_keys:
        if key in rule:
            base[key] = normalize_value(rule[key])

    return canonicalize(base)


def dict_diff(old: dict, new: dict):
    keys = sorted(set(old.keys()) | set(new.keys()))
    diff = {}

    for key in keys:
        old_val = old.get(key)
        new_val = new.get(key)
        if normalize_value(old_val) != normalize_value(new_val):
            diff[key] = {"old": old_val, "new": new_val}

    return diff


def compare_entries(removed_list, added_list, identity_func):
    removed = [deepcopy(x) for x in removed_list]
    added = [deepcopy(x) for x in added_list]

    # suppress exact identical remove/add noise
    used_added = set()
    remaining_removed = []

    for r in removed:
        found_match = False
        r_can = canonicalize(r)
        for j, a in enumerate(added):
            if j in used_added:
                continue
            if r_can == canonicalize(a):
                used_added.add(j)
                found_match = True
                break
        if not found_match:
            remaining_removed.append(r)

    remaining_added = [a for j, a in enumerate(added) if j not in used_added]

    # compare by identity for modifications
    removed_by_id = {}
    for r in remaining_removed:
        removed_by_id.setdefault(identity_func(r), []).append(r)

    added_by_id = {}
    for a in remaining_added:
        added_by_id.setdefault(identity_func(a), []).append(a)

    modified = []
    consumed_removed = set()
    consumed_added = set()

    for entry_id in set(removed_by_id) & set(added_by_id):
        old_items = removed_by_id[entry_id]
        new_items = added_by_id[entry_id]
        pair_count = min(len(old_items), len(new_items))

        for idx in range(pair_count):
            old_entry = old_items[idx]
            new_entry = new_items[idx]

            if canonicalize(old_entry) != canonicalize(new_entry):
                modified.append({
                    "identity": entry_id,
                    "old": old_entry,
                    "new": new_entry,
                    "changes": dict_diff(old_entry, new_entry)
                })

            consumed_removed.add(id(old_entry))
            consumed_added.add(id(new_entry))

    net_removed = [r for r in remaining_removed if id(r) not in consumed_removed]
    net_new = [a for a in remaining_added if id(a) not in consumed_added]

    return {
        "net_new": net_new,
        "net_removed": net_removed,
        "modified": modified
    }


def parse_terraform_plan(file_path: str):
    content = Path(file_path).read_text(encoding="utf-8", errors="ignore")

    result = {
        "plan_summary": extract_plan_summary(content),
        "categorized_changes": {
            "route_changes": [],
            "security_group_changes": [],
            "other_changes": []
        },
        "category_counts": {
            "route_changes": 0,
            "security_group_changes": 0,
            "other_changes": 0
        }
    }

    for block in split_resource_blocks(content):
        entry = {
            "resource": block["resource"],
            "action": block["action"],
            "raw_action": block["raw_action"]
        }

        if block["category"] == "route_changes":
            raw_routes = extract_route_changes_raw(block["block_text"])
            entry["route_details"] = compare_entries(
                raw_routes["removed_routes"],
                raw_routes["added_routes"],
                route_identity
            )

        elif block["category"] == "security_group_changes":
            raw_sg = extract_security_group_changes_raw(block["block_text"])
            entry["security_group_details"] = {
                "ingress": compare_entries(
                    raw_sg["ingress"]["removed"],
                    raw_sg["ingress"]["added"],
                    sg_rule_identity
                ),
                "egress": compare_entries(
                    raw_sg["egress"]["removed"],
                    raw_sg["egress"]["added"],
                    sg_rule_identity
                )
            }

        result["categorized_changes"][block["category"]].append(entry)
        result["category_counts"][block["category"]] += 1

    return result


def write_json_output(input_txt_file: str, output_json_file: str = None):
    parsed = parse_terraform_plan(input_txt_file)

    if output_json_file is None:
        output_json_file = str(Path(input_txt_file).with_suffix(".json"))

    with open(output_json_file, "w", encoding="utf-8") as f:
        json.dump(parsed, f, indent=2)

    print(f"JSON summary written to: {output_json_file}")


if __name__ == "__main__":
    input_file = "plan.txt"
    output_file = "prod-clean-diff-summary.json"
    write_json_output(input_file, output_file)