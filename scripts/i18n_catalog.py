"""Extract UI text and exchange JSON/CSV catalogs with translators."""

import argparse
import ast
import csv
import json
import re
import string
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOGS = ROOT / "src" / "desktop_agent" / "locales"
UI = ROOT / "src" / "desktop_agent" / "ui"
TEXT_CALLS = {
    "translate",
    "QLabel",
    "QPushButton",
    "QGroupBox",
    "QMenu",
    "QAction",
    "setText",
    "setTitle",
    "setToolTip",
    "setPlaceholderText",
    "setAccessibleName",
    "addRow",
    "addItem",
}


def read_catalog(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()
    ):
        raise ValueError(f"Invalid string catalog: {path}")
    return value


def write_catalog(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extract_sources():
    for path in UI.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else getattr(node.func, "id", "")
                )
                first = node.args[0]
                if (
                    name in TEXT_CALLS
                    and isinstance(first, ast.Constant)
                    and isinstance(first.value, str)
                ):
                    text = first.value.strip()
                    if text and not text.startswith(("#", "<")) and "\n" not in text:
                        yield text
            if (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "descriptions"
                    for target in node.targets
                )
                and isinstance(node.value, ast.Dict)
            ):
                for value in node.value.values:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        yield value.value
            if (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "_EXAMPLE_ACTIONS"
                    for target in node.targets
                )
                and isinstance(node.value, ast.Tuple)
            ):
                for item in node.value.elts:
                    if (
                        isinstance(item, ast.Tuple)
                        and item.elts
                        and isinstance(item.elts[0], ast.Constant)
                    ):
                        yield item.elts[0].value


def sync_english():
    path = CATALOGS / "en.json"
    catalog = read_catalog(path)
    existing_values = set(catalog.values())
    for text in sorted(set(extract_sources())):
        if text not in catalog and text not in existing_values:
            catalog[text] = text
    # Include phrases already translated in a catalog even if they originate
    # in data tables rather than a direct Qt constructor call.
    for locale_path in sorted(CATALOGS.glob("*.json")):
        for key in read_catalog(locale_path):
            if not key.startswith("__") and key not in catalog and key not in existing_values:
                catalog[key] = key
    write_catalog(path, catalog)
    return catalog


def placeholders(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def check_translation(english, translated):
    errors = []
    for key, value in translated.items():
        if key.startswith("__") or not value or key not in english:
            continue
        try:
            if placeholders(value) != placeholders(english[key]):
                errors.append(key)
        except ValueError:
            errors.append(key)
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("extract", help="Add newly discovered English UI strings to en.json")
    template = sub.add_parser("template", help="Create a JSON catalog for a translator")
    template.add_argument("--name", required=True, help="Native language name")
    template.add_argument("--output", required=True, type=Path)
    export = sub.add_parser("export-csv", help="Export source and existing translation to CSV")
    export.add_argument("--language", required=True)
    export.add_argument("--output", required=True, type=Path)
    importer = sub.add_parser("import-csv", help="Convert a translated CSV to a JSON catalog")
    importer.add_argument("--language", required=True)
    importer.add_argument("--name", required=True)
    importer.add_argument("--input", required=True, type=Path)
    audit = sub.add_parser("audit", help="Report missing strings and invalid placeholders")
    audit.add_argument("--language", required=True)
    args = parser.parse_args()
    english = sync_english() if args.command == "extract" else read_catalog(CATALOGS / "en.json")
    english = {key: value for key, value in english.items() if not key.startswith("__")}
    if args.command == "extract":
        print(f"English catalog: {len(english)} strings")
        return
    if args.command == "template":
        write_catalog(args.output, {"__language_name__": args.name, **english})
        print(f"Created {args.output}")
        return
    if not re.fullmatch(r"[a-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*", args.language):
        parser.error("Use a language code such as de or pt-BR")
    path = CATALOGS / f"{args.language}.json"
    if args.command == "import-csv":
        with args.input.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        translated = {"__language_name__": args.name}
        for row in rows:
            key = row.get("key", "")
            if key not in english or key in translated:
                raise ValueError(f"Unknown or duplicate key: {key}")
            translated[key] = row.get("translation", "").strip()
        errors = check_translation(english, translated)
        if errors:
            raise ValueError("Invalid placeholders: " + ", ".join(errors))
        write_catalog(path, translated)
        print(f"Imported {len(translated) - 1} entries into {path}")
        return
    translated = read_catalog(path) if path.exists() else {}
    if args.command == "export-csv":
        with args.output.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=("key", "source", "translation"))
            writer.writeheader()
            for key, source in english.items():
                writer.writerow(
                    {"key": key, "source": source, "translation": translated.get(key, "")}
                )
        print(f"Exported {len(english)} strings to {args.output}")
        return
    missing = [key for key in english if not translated.get(key, "").strip()]
    errors = check_translation(english, translated)
    print(
        f"{args.language}: {len(english) - len(missing)}/{len(english)} translated; "
        f"{len(missing)} missing; {len(errors)} invalid placeholders"
    )
    for key in missing:
        print(f"MISSING: {key}")
    for key in errors:
        print(f"INVALID PLACEHOLDERS: {key}")


if __name__ == "__main__":
    main()
