"""Inspect a local image using the monitor's OCR pipeline. No Telegram or match lookups."""
import argparse
from pathlib import Path
import sys
import tomllib

import pytesseract
import ocr


ROOT = Path(__file__).resolve().parent


def debug_image(path, langs, out_dir):
    events = []
    with ocr.observe_ocr(events.append):
        text, note = ocr.ocr_image(path, langs)

    print(f"Image: {path.name}\nLanguages requested: {langs}")
    print("Boxes: (left, top, right, bottom) in original image pixels; right/bottom excluded.")
    accepted = False
    tile_inputs = {}
    for event in events:
        kind = event["kind"]
        if kind == "source":
            print(f"Original: {event['size']}; slip crop: {event['slip']}")
        elif kind == "prepared":
            image, name = event["image"], event["name"]
            out_dir.mkdir(parents=True, exist_ok=True)
            output = out_dir / ("debug_processed.png" if name == "full" else "debug_slip_processed.png")
            image.save(output)
            print(f"Saved {name} pass {image.size}: {output}")
            # Normal operation requests TSV. Ask for unfiltered TXT on the very same pixels.
            raw = pytesseract.image_to_string(image, lang=event["lang"])
            print(f"--- raw {name} TXT (default PSM, {len(raw)} characters) ---")
            sys.stdout.write(raw)
            if not raw.endswith("\n"):
                print()
            print(f"--- end raw {name} TXT ---")
        elif kind == "candidate":
            print(f"Visited {event['color']} candidate: {event['box']}")
        elif kind == "tile_input":
            tile_inputs[event["box"]] = event["image"]
        elif kind == "pair":
            print(f"Trying highlighted {event['box']} with dark neighbor {event['peer']}")
        elif kind == "read":
            allow = f" allowlist={event['allow']}" if event.get("allow") else ""
            print(f"Read {event['box']} lang={event['lang']} PSM={event['psm']}{allow}: {event['raw']!r}")
        elif kind == "accepted":
            print(f"Accepted {event['box']}: {event['marker']}")
            if event["box"] in tile_inputs:
                output = out_dir / "debug_selected.png"
                tile_inputs[event["box"]].save(output)
                print(f"Saved accepted tile input: {output}")
            accepted = True
        elif kind == "error":
            print(f"OCR error ({event['stage']}): {event['error']}")
    if not accepted:
        print("No highlighted tile accepted.")
    print(f"\n--- Actual parser input ({note}) ---")
    print(text or "")
    return text is not None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--langs", help="override ocr_languages from config.toml (default: eng+rus)")
    args = parser.parse_args()
    try:
        langs = args.langs
        if langs is None:
            config = ROOT / "config.toml"
            settings = tomllib.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
            langs = settings.get("ocr_languages", "eng+rus")
        if not args.image.is_file():
            parser.error(f"not an image file: {args.image}")
        print(f"Tesseract: {pytesseract.get_tesseract_version()}")
        print("Installed languages:", ", ".join(sorted(pytesseract.get_languages())))
        return 0 if debug_image(args.image, langs, ROOT / "data") else 1
    except (OSError, ValueError, pytesseract.TesseractNotFoundError, pytesseract.TesseractError) as e:
        parser.exit(1, f"OCR debug failed: {e}\n")


if __name__ == "__main__":
    raise SystemExit(main())
