"""What the harness needs of the GLM-OCR SDK besides its command line (C113, C119).

It runs only inside the SDK's environment, the uv project it lies in. It imports
nothing of the repository, and the repository imports nothing of the SDK. The
SDK's own batch command, ``glmocr parse``, parses the pages; this does the rest.

    driver.py configure --env-file F --output F    < {"pipeline.a.b": value, ...}
        write the installed ``config.yaml`` with those keys changed, mode 0600,
        and print what ``load_config`` makes of it, as the command will run it,
        and what the shipped file alone says
    driver.py reformat --raw DIR --output DIR      < {a result_formatter section}
        run the SDK's result formatter over raw JSON again (owner question 8)
    driver.py layout-time --config F --env-file F IMAGE...
        time the SDK's layout detection on each image

``configure`` reads the changes, which hold the engine's headers, from standard
input, and writes what it answers, which holds them too, to standard output, so
that no file but the configuration holds them.
"""

import argparse
import importlib
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any, cast

# What the baseline's figures can depend on, beside the SDK itself.
PACKAGES = (
    "numpy",
    "opencv-python-headless",
    "pillow",
    "pymupdf",
    "pypdfium2",
    "torch",
    "torchvision",
    "transformers",
)

# The keys the shipped file leaves out, in comments, which a run adds.
LEFT_OUT = frozenset({"pipeline.layout.device"})


def changed(shipped: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of ``shipped`` with each dotted key of ``changes`` set. Each key
    has to be there, or be one the shipped file leaves out (``LEFT_OUT``), so
    that a key the SDK does not have, as after a release renames one, is refused
    and not added."""
    # Copied by hand: the shipped file has number keys, which JSON would not keep.
    result = cast("dict[str, Any]", _copied(shipped))
    for dotted, value in changes.items():
        *parents, last = dotted.split(".")
        section = result
        for parent in parents:
            child = section.get(parent)
            if not isinstance(child, dict):
                raise KeyError(f"the shipped configuration has no {dotted}")
            section = cast("dict[str, Any]", child)
        if last not in section and dotted not in LEFT_OUT:
            raise KeyError(f"the shipped configuration has no {dotted}")
        section[last] = value
    return result


def _copied(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _copied(v) for k, v in cast("dict[Any, Any]", value).items()}
    if isinstance(value, list):
        return [_copied(v) for v in cast("list[Any]", value)]
    return value


def _load(config: Path, env_file: Path) -> dict[str, Any]:
    """What the SDK makes of ``config`` when ``glmocr parse --mode selfhosted
    --env-file`` runs with it: the same call, with the same arguments."""
    module = importlib.import_module("glmocr.config")
    loaded = module.load_config(
        str(config),
        api_key=None,
        mode="selfhosted",
        env_file=str(env_file),
        layout_device=None,
        _dotted={},
    )
    return cast("dict[str, Any]", loaded.to_dict())


def _as_shipped(config: Path) -> dict[str, Any]:
    """What ``config`` says by itself, with no variable and no ``.env`` applied,
    so that nothing from either can be on both sides of the comparison."""
    module = importlib.import_module("glmocr.config")
    return cast("dict[str, Any]", module.GlmOcrConfig.from_yaml(str(config)).to_dict())


def _shipped_path() -> Path:
    package = importlib.import_module("glmocr")
    return Path(cast(str, package.__file__)).with_name("config.yaml")


def configure(env_file: Path, output: Path, changes: Mapping[str, Any]) -> None:
    yaml = importlib.import_module("yaml")
    shipped = _shipped_path()
    data = yaml.safe_load(shipped.read_text("utf-8"))
    text = yaml.safe_dump(changed(data, changes), sort_keys=False)
    output.unlink(missing_ok=True)
    # Readable by its owner only, from the moment it exists: it holds the
    # engine's headers.
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as written:
        written.write(text)
    answer = {
        "version": metadata.version("glmocr"),
        "packages": {name: metadata.version(name) for name in PACKAGES},
        "effective": _load(output, env_file),
        "shipped": _as_shipped(shipped),
    }
    print(json.dumps(answer))


def reformat(raw: Path, output: Path, section: Mapping[str, Any]) -> None:
    """Write ``<output>/<name>.md`` for each ``<raw>/<name>.json``, the raw JSON
    of one image, as the SDK's formatter with the ``section`` settings writes it.
    No file is written where the SDK would write none, for an empty result."""
    config = importlib.import_module("glmocr.config")
    formatting = importlib.import_module("glmocr.postprocess")
    formatter = formatting.ResultFormatter(
        config.ResultFormatterConfig.model_validate(section)
    )
    for path in sorted(raw.rglob("*.json")):
        pages = cast("list[list[dict[str, Any]]]", json.loads(path.read_bytes()))
        # The formatter refers to a picture only if it was given it. The crops
        # are not kept, and only their names go into the Markdown.
        pictures = {
            (number, *region["bbox_2d"]): True
            for number, regions in enumerate(pages)
            for region in regions
            if region.get("bbox_2d")
        }
        _, markdown, _ = formatter.process(pages, cropped_images=pictures)
        if markdown.strip():
            target = output / path.relative_to(raw).with_suffix(".md")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(markdown, encoding="utf-8")


def layout_time(config: Path, env_file: Path, images: Sequence[Path]) -> None:
    """Print the seconds the SDK's layout detection takes on each image, loading
    the model first and leaving that out."""
    loading = importlib.import_module("glmocr.config")
    layout = importlib.import_module("glmocr.layout")
    pillow = importlib.import_module("PIL.Image")
    torch = importlib.import_module("torch")
    loaded = loading.load_config(str(config), env_file=str(env_file))
    detector = layout.PPDocLayoutDetector(loaded.pipeline.layout)
    detector.start()
    seconds: dict[str, float] = {}
    for path in images:
        with pillow.open(path) as image:
            image.load()
            started = time.perf_counter()
            detector.process([image], use_polygon=loaded.pipeline.layout.use_polygon)
            seconds[path.name] = time.perf_counter() - started
    detector.stop()
    print(json.dumps({"threads": torch.get_num_threads(), "seconds": seconds}))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="driver.py")
    commands = parser.add_subparsers(dest="command", required=True)
    configuring = commands.add_parser("configure")
    configuring.add_argument("--env-file", type=Path, required=True)
    configuring.add_argument("--output", type=Path, required=True)
    formatting = commands.add_parser("reformat")
    formatting.add_argument("--raw", type=Path, required=True)
    formatting.add_argument("--output", type=Path, required=True)
    timing = commands.add_parser("layout-time")
    timing.add_argument("--config", type=Path, required=True)
    timing.add_argument("--env-file", type=Path, required=True)
    timing.add_argument("images", type=Path, nargs="+")
    arguments = parser.parse_args(argv)
    if arguments.command == "configure":
        configure(arguments.env_file, arguments.output, json.load(sys.stdin))
    elif arguments.command == "reformat":
        reformat(arguments.raw, arguments.output, json.load(sys.stdin))
    else:
        layout_time(arguments.config, arguments.env_file, arguments.images)
    return 0


if __name__ == "__main__":
    sys.exit(main())
