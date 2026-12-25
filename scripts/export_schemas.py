"""Export the canonical Pydantic v1 contracts as committed JSON Schemas."""

import json
from pathlib import Path

from portraitune.contracts import CONTRACTS


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    output = ROOT / "schemas" / "v1"
    output.mkdir(parents=True, exist_ok=True)
    for name, model in CONTRACTS.items():
        path = output / f"{name}.schema.json"
        schema = model.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        # Use bytes so Windows does not translate canonical LF newlines to CRLF.
        path.write_bytes(
            (json.dumps(schema, indent=2, sort_keys=True) + "\n").encode("utf-8")
        )
        print(path.relative_to(ROOT).as_posix())


if __name__ == "__main__":
    main()
