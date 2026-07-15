import json
import os
import tempfile
from pathlib import Path


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def write_stage(
    project_dir: Path,
    stage: str,
    inputs: dict[str, str],
    outputs: dict[str, str],
) -> Path:
    path = project_dir / "stages" / f"{stage}.json"
    write_json(
        path,
        {
            "schema_version": "1.0",
            "stage": stage,
            "inputs": inputs,
            "outputs": outputs,
        },
    )
    return path


def stage_is_current(
    project_dir: Path,
    stage: str,
    inputs: dict[str, str],
) -> bool:
    path = project_dir / "stages" / f"{stage}.json"
    if not path.exists():
        return False
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    return value.get("inputs") == inputs and all(
        Path(item).exists() for item in value.get("outputs", {}).values()
    )
