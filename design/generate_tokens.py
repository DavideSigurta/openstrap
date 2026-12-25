#!/usr/bin/env python3
"""Generate platform design token files from design/tokens.json.

Uses Python 3 standard library only so it can run anywhere without a virtualenv.
Emits CSS custom properties for the desktop Web App (src/web/src/styles/tokens.css)
and SwiftUI tokens for the iOS App (src/ios/WhoopApp/Design/DesignTokens.generated.swift),
and verifies synchronization via --check.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TOKENS_PATH = REPO_ROOT / "design" / "tokens.json"
DEFAULT_CSS_OUTPUT = REPO_ROOT / "src" / "web" / "src" / "styles" / "tokens.css"
DEFAULT_SWIFT_OUTPUT = (
    REPO_ROOT / "src" / "ios" / "WhoopApp" / "Design" / "DesignTokens.generated.swift"
)

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{6})$")
_RGBA_COLOR_RE = re.compile(
    r"^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*([0-9]*\.?[0-9]+)\s*\)$"
)
_PX_DIM_RE = re.compile(r"^(-?[0-9]+(?:\.[0-9]+)?)px$")
_EM_DIM_RE = re.compile(r"^(-?[0-9]+(?:\.[0-9]+)?)em$")

_SWIFT_TRACKING_BASE_PT: Dict[str, float] = {
    "label": 11.0,
}
_SWIFT_TRACKING_DEFAULT_BASE_PT = 14.0

_SWIFT_WEIGHT_MAP: Dict[int, str] = {
    100: ".ultraLight",
    200: ".thin",
    300: ".light",
    400: ".regular",
    500: ".medium",
    600: ".semibold",
    700: ".bold",
    800: ".heavy",
    900: ".black",
}


def to_kebab(segment: str) -> str:
    """Convert a camelCase or mixed token key segment to lowercase kebab-case."""
    return _CAMEL_BOUNDARY.sub("-", segment).replace("_", "-").lower()


def format_css_var_name(path: Tuple[str, ...]) -> str:
    """Map a token JSON key path to a deterministic CSS custom property name.

    Drops the outer 'typography' namespace so typography variables stay idiomatic
    (--font-family-sans, --font-size-body, --letter-spacing-label, --tabular-nums).
    """
    parts = path[1:] if path and path[0] == "typography" else path
    return "--" + "-".join(to_kebab(part) for part in parts)


def collect_tokens(
    node: Dict[str, Any],
    prefix: Tuple[str, ...] = (),
) -> List[Tuple[str, Tuple[str, ...], str]]:
    """Flatten DTCG-inspired token tree into (group_label, key_path, value) tuples."""
    entries: List[Tuple[str, Tuple[str, ...], str]] = []
    for key, value in node.items():
        if key.startswith("$"):
            continue
        current_path = prefix + (key,)
        if isinstance(value, dict) and "$value" in value:
            raw_value = value["$value"]
            if not isinstance(raw_value, (str, int, float)):
                raise ValueError(
                    f"Unsupported $value type at {'.'.join(current_path)}: {type(raw_value).__name__}"
                )
            group_label = " / ".join(current_path[:2]) if len(current_path) > 2 else current_path[0]
            entries.append((group_label, current_path, str(raw_value)))
        elif isinstance(value, dict):
            entries.extend(collect_tokens(value, current_path))
        else:
            raise ValueError(f"Unexpected non-object token node at {'.'.join(current_path)}")
    return entries


def render_css(tokens: Dict[str, Any]) -> str:
    """Render deterministic CSS custom properties and base dark anti-halation helpers."""
    entries = collect_tokens(tokens)
    seen_vars: set[str] = set()

    lines: List[str] = [
        "/* AUTO-GENERATED FILE — DO NOT EDIT DIRECTLY.",
        " * Source of truth: design/tokens.json",
        " * Regenerate with: python3 design/generate_tokens.py",
        " */",
        "",
        ":root {",
        "  color-scheme: dark;",
    ]

    current_group: str | None = None
    tracking_aliases: List[Tuple[str, str]] = []
    for group_label, path, value in entries:
        # PostScript font names are iOS-only (used by SwiftUI Font.custom).
        if len(path) >= 2 and path[0] == "typography" and path[1] == "postScriptName":
            continue

        var_name = format_css_var_name(path)
        if var_name in seen_vars:
            raise ValueError(f"Duplicate CSS custom property name: {var_name}")
        seen_vars.add(var_name)

        if group_label != current_group:
            lines.append("")
            lines.append(f"  /* {group_label} */")
            current_group = group_label
        lines.append(f"  {var_name}: {value};")

        if len(path) == 3 and path[0] == "typography" and path[1] == "letterSpacing":
            tracking_aliases.append((f"--tracking-{to_kebab(path[2])}", f"var({var_name})"))

    if tracking_aliases:
        lines.append("")
        lines.append("  /* typography / tracking aliases */")
        for alias_name, alias_val in tracking_aliases:
            if alias_name in seen_vars:
                raise ValueError(f"Duplicate CSS custom property name: {alias_name}")
            seen_vars.add(alias_name)
            lines.append(f"  {alias_name}: {alias_val};")

    lines.extend(
        [
            "}",
            "",
            "/* Base dark anti-halation defaults */",
            "html,",
            "body {",
            "  background-color: var(--color-bg-canvas);",
            "  color: var(--color-text-primary);",
            "  font-family: var(--font-family-sans);",
            "  font-size: var(--font-size-body);",
            "  line-height: var(--line-height-normal);",
            "  -webkit-font-smoothing: antialiased;",
            "  -moz-osx-font-smoothing: grayscale;",
            "  text-rendering: optimizeLegibility;",
            "}",
            "",
            ".tabular-nums {",
            "  font-variant-numeric: var(--tabular-nums);",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def to_camel(parts: Tuple[str, ...]) -> str:
    """Convert a sequence of token key segments into a lowerCamelCase Swift identifier."""
    chunks: List[str] = []
    for part in parts:
        for sub in re.split(r"[-_]", part):
            if sub:
                chunks.append(sub)
    if not chunks:
        raise ValueError("Cannot build Swift identifier from empty token path.")
    first = chunks[0]
    head = first[0].lower() + first[1:]
    tail = "".join(c[0].upper() + c[1:] for c in chunks[1:])
    return head + tail


def format_swift_color(raw: str, path: Tuple[str, ...]) -> str:
    """Convert a #RRGGBB or rgba(r, g, b, a) color string to SwiftUI.Color."""
    hex_match = _HEX_COLOR_RE.match(raw.strip())
    if hex_match:
        hex_str = hex_match.group(1)
        r = int(hex_str[0:2], 16) / 255.0
        g = int(hex_str[2:4], 16) / 255.0
        b = int(hex_str[4:6], 16) / 255.0
        return f"SwiftUI.Color(red: {r:.4f}, green: {g:.4f}, blue: {b:.4f}, opacity: 1.0000)"

    rgba_match = _RGBA_COLOR_RE.match(raw.strip())
    if rgba_match:
        r = int(rgba_match.group(1)) / 255.0
        g = int(rgba_match.group(2)) / 255.0
        b = int(rgba_match.group(3)) / 255.0
        a = float(rgba_match.group(4))
        return f"SwiftUI.Color(red: {r:.4f}, green: {g:.4f}, blue: {b:.4f}, opacity: {a:.4f})"

    raise ValueError(f"Unsupported color format at {'.'.join(path)}: {raw!r}")


def format_swift_px(raw: str, path: Tuple[str, ...]) -> str:
    """Convert a pixel dimension string (e.g. '16px') to a clean CGFloat literal."""
    match = _PX_DIM_RE.match(raw.strip())
    if not match:
        raise ValueError(f"Unsupported pixel dimension at {'.'.join(path)}: {raw!r}")
    num_str = match.group(1)
    value = float(num_str)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def format_swift_tracking(raw: str, leaf: str, path: Tuple[str, ...]) -> str:
    """Convert an em letterSpacing string to a CGFloat point value for SwiftUI .tracking()."""
    match = _EM_DIM_RE.match(raw.strip())
    if not match:
        raise ValueError(f"Unsupported em dimension at {'.'.join(path)}: {raw!r}")
    em_val = float(match.group(1))
    base_pt = _SWIFT_TRACKING_BASE_PT.get(leaf, _SWIFT_TRACKING_DEFAULT_BASE_PT)
    pt_val = round(em_val * base_pt, 2)
    return "0" if pt_val == 0 else f"{pt_val:g}"


def is_color_value(raw: str) -> bool:
    stripped = raw.strip()
    return bool(_HEX_COLOR_RE.match(stripped) or _RGBA_COLOR_RE.match(stripped))


def render_swift(tokens: Dict[str, Any]) -> str:
    """Render deterministic SwiftUI design tokens (WH.Color, WH.Font, WH.FontFamily, WH.Tracking, WH.Ring, WH.Chart, WH.Radius, WH.Space)."""
    entries = collect_tokens(tokens)

    color_groups: Dict[str, List[Tuple[str, str]]] = {}
    font_sizes: List[Tuple[str, str]] = []
    font_weights: List[Tuple[str, str]] = []
    font_families: List[Tuple[str, str]] = []
    trackings: List[Tuple[str, str, str]] = []
    ring_items: List[Tuple[str, str, str]] = []
    chart_items: List[Tuple[str, str, str]] = []
    radii: List[Tuple[str, str]] = []
    spaces: List[Tuple[str, str]] = []

    for _group_label, path, value in entries:
        root = path[0]
        if root == "color" and len(path) >= 2:
            subgroup = path[1]
            ident = to_camel(path[1:])
            swift_val = format_swift_color(value, path)
            color_groups.setdefault(subgroup, []).append((ident, swift_val))
        elif root == "typography" and len(path) == 3:
            sub, leaf = path[1], path[2]
            if sub == "fontSize":
                ident = to_camel(("size", leaf))
                font_sizes.append((ident, format_swift_px(value, path)))
            elif sub == "fontWeight":
                ident = to_camel(("weight", leaf))
                weight_int = int(float(value))
                if weight_int not in _SWIFT_WEIGHT_MAP:
                    raise ValueError(f"Unsupported fontWeight at {'.'.join(path)}: {value}")
                font_weights.append((ident, _SWIFT_WEIGHT_MAP[weight_int]))
            elif sub == "postScriptName":
                ident = to_camel((leaf,))
                font_families.append((ident, value))
            elif sub == "letterSpacing":
                ident = to_camel((leaf,))
                trackings.append((ident, format_swift_tracking(value, leaf, path), value))
        elif root == "ring" and len(path) == 2:
            ident = to_camel((path[1],))
            if is_color_value(value):
                ring_items.append((ident, "SwiftUI.Color", format_swift_color(value, path)))
            else:
                ring_items.append((ident, "CGFloat", format_swift_px(value, path)))
        elif root == "chart" and len(path) == 2:
            ident = to_camel((path[1],))
            if is_color_value(value):
                chart_items.append((ident, "SwiftUI.Color", format_swift_color(value, path)))
            else:
                chart_items.append((ident, "CGFloat", format_swift_px(value, path)))
        elif root == "radius" and len(path) == 2:
            ident = to_camel((path[1],))
            radii.append((ident, format_swift_px(value, path)))
        elif root == "spacing" and len(path) == 2:
            key = path[1]
            ident = f"s{key}" if key[0].isdigit() else to_camel((key,))
            spaces.append((ident, format_swift_px(value, path)))

    lines: List[str] = [
        "// AUTO-GENERATED FILE — DO NOT EDIT DIRECTLY.",
        "// Source of truth: design/tokens.json",
        "// Regenerate with: python3 design/generate_tokens.py --swift",
        "",
        "import SwiftUI",
        "",
        "enum WH {",
        "    enum Color {",
    ]

    first_group = True
    for subgroup, items in color_groups.items():
        if not first_group:
            lines.append("")
        first_group = False
        lines.append(f"        // {subgroup}")
        for ident, swift_val in items:
            lines.append(f"        static let {ident} = {swift_val}")

    lines.extend(
        [
            "    }",
            "",
            "    enum Font {",
            "        // fontSize",
        ]
    )
    for ident, px_val in font_sizes:
        lines.append(f"        static let {ident}: CGFloat = {px_val}")

    lines.extend(["", "        // fontWeight"])
    for ident, weight_val in font_weights:
        lines.append(f"        static let {ident}: SwiftUI.Font.Weight = {weight_val}")

    lines.append("    }")

    if font_families:
        lines.extend(["", "    enum FontFamily {"])
        for ident, ps_name in font_families:
            lines.append(f'        static let {ident}: String = "{ps_name}"')
        lines.append("    }")

    if trackings:
        lines.extend(["", "    enum Tracking {"])
        for ident, pt_val, raw_em in trackings:
            lines.append(f"        static let {ident}: CGFloat = {pt_val} // {raw_em}")
        lines.append("    }")

    if ring_items:
        lines.extend(["", "    enum Ring {"])
        for ident, swift_type, swift_val in ring_items:
            if swift_type == "CGFloat":
                lines.append(f"        static let {ident}: CGFloat = {swift_val}")
            else:
                lines.append(f"        static let {ident} = {swift_val}")
        lines.append("    }")

    if chart_items:
        lines.extend(["", "    enum Chart {"])
        for ident, swift_type, swift_val in chart_items:
            if swift_type == "CGFloat":
                lines.append(f"        static let {ident}: CGFloat = {swift_val}")
            else:
                lines.append(f"        static let {ident} = {swift_val}")
        lines.append("    }")

    lines.extend(
        [
            "",
            "    enum Radius {",
        ]
    )
    for ident, px_val in radii:
        lines.append(f"        static let {ident}: CGFloat = {px_val}")

    lines.extend(
        [
            "    }",
            "",
            "    enum Space {",
        ]
    )
    for ident, px_val in spaces:
        lines.append(f"        static let {ident}: CGFloat = {px_val}")

    lines.extend(
        [
            "    }",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def _check_file(target: Path, rendered: str, tokens_path: Path) -> bool:
    if not target.is_file():
        print(
            f"drift: generated file is missing ({target}). "
            "Run: python3 design/generate_tokens.py",
            file=sys.stderr,
        )
        return False
    existing = target.read_text(encoding="utf-8")
    if existing != rendered:
        print(
            f"drift: {target} is out of sync with {tokens_path}. "
            "Run: python3 design/generate_tokens.py",
            file=sys.stderr,
        )
        return False
    print(f"ok: {target} is up to date.")
    return True


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate deterministic CSS and SwiftUI design tokens from design/tokens.json."
    )
    parser.add_argument(
        "--tokens",
        type=Path,
        default=DEFAULT_TOKENS_PATH,
        help="Path to source tokens.json (default: design/tokens.json).",
    )
    parser.add_argument(
        "--css",
        action="store_true",
        help="Generate/check CSS output only (default generates/checks both CSS and Swift).",
    )
    parser.add_argument(
        "--swift",
        action="store_true",
        help="Generate/check SwiftUI output only (default generates/checks both CSS and Swift).",
    )
    parser.add_argument(
        "--css-out",
        type=Path,
        default=DEFAULT_CSS_OUTPUT,
        help="Path to generated CSS file (default: src/web/src/styles/tokens.css).",
    )
    parser.add_argument(
        "--swift-out",
        type=Path,
        default=DEFAULT_SWIFT_OUTPUT,
        help=(
            "Path to generated SwiftUI file "
            "(default: src/ios/WhoopApp/Design/DesignTokens.generated.swift)."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify generated outputs are up to date without writing files; exits non-zero on drift.",
    )
    return parser.parse_args(argv)


def main(argv: List[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)

    if not args.tokens.is_file():
        print(f"error: tokens file not found: {args.tokens}", file=sys.stderr)
        return 1

    with args.tokens.open("r", encoding="utf-8") as fh:
        tokens = json.load(fh)

    run_css = args.css or not args.swift
    run_swift = args.swift or not args.css

    outputs: List[Tuple[Path, str]] = []
    if run_css:
        outputs.append((args.css_out, render_css(tokens)))
    if run_swift:
        outputs.append((args.swift_out, render_swift(tokens)))

    if args.check:
        all_ok = True
        for path, rendered in outputs:
            if not _check_file(path, rendered, args.tokens):
                all_ok = False
        return 0 if all_ok else 1

    for path, rendered in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8")
        print(f"generated: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
