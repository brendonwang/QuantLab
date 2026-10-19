#!/usr/bin/env python3
"""Export one explicitly synthetic Ridge bundle for cross-platform smoke checks."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from colab_browser_smoke import ROOT, synthetic_model_bundle

SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def export_smoke(source_revision: str, output_directory: Path) -> dict[str, object]:
    if not SHA.fullmatch(source_revision):
        raise ValueError("source revision must be a full lowercase Git SHA")
    actual_revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if actual_revision != source_revision:
        raise ValueError("source revision does not match the checked-out HEAD")
    if not output_directory.is_absolute() or not re.fullmatch(
        r"[A-Za-z0-9._-]{1,128}", output_directory.name
    ) or output_directory.name in {".", ".."}:
        raise ValueError("output directory must be an absolute path with a simple name")
    if output_directory.exists() or output_directory.is_symlink():
        raise FileExistsError(output_directory)
    parent = output_directory.parent
    if not parent.is_dir() or parent.is_symlink():
        raise ValueError("output parent must be an existing, non-symlink directory")
    resolved_parent = parent.resolve()
    try:
        resolved_parent.relative_to(ROOT.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("smoke artifacts must be written outside the source checkout")
    output_directory = resolved_parent / output_directory.name

    bundle = synthetic_model_bundle(source_revision)
    core_source = str(ROOT / "packages" / "quantlab_core" / "src")
    if core_source not in sys.path:
        sys.path.insert(0, core_source)
    from quantlab_core import load_model_bundle

    _, metadata = load_model_bundle(bundle)
    job = metadata["training_job"]
    if (
        metadata.get("source_revision") != source_revision
        or job["dataset"]["provider"] != "synthetic"
        or job["model"]["type"] != "ridge"
    ):
        raise ValueError("exported smoke bundle does not match its declared source and fixture")
    receipt = {
        "format": "quantlab-synthetic-model-smoke-v1",
        "source_sha": source_revision,
        "model_type": "ridge",
        "target": job["target"]["name"],
        "synthetic_only": True,
        "performance_claim": False,
        "training_result_import": (
            "pending eligible provider snapshot and affirmative data-rights review"
        ),
        "synthetic_fixture_manifest_sha256": job["dataset"]["manifest_sha256"],
        "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
    }
    with tempfile.TemporaryDirectory(prefix=".quantlab-ridge-smoke-", dir=parent) as temporary:
        stage = Path(temporary) / output_directory.name
        stage.mkdir(mode=0o700)
        (stage / "model.qmodel").write_bytes(bundle)
        (stage / "smoke-result.json").write_text(
            json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        stage.rename(output_directory)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    if platform.system() != "Linux":
        raise SystemExit("This synthetic model export is restricted to Linux/Colab.")
    receipt = export_smoke(args.source_revision, args.output_directory)
    print(
        "COLAB_MODEL_SMOKE "
        f"SOURCE_SHA={receipt['source_sha']} "
        f"MODEL_SHA256={receipt['model_bundle_sha256']} "
        f"FIXTURE_SHA256={receipt['synthetic_fixture_manifest_sha256']} "
        "MODEL=ridge SYNTHETIC_ONLY=true PERFORMANCE_CLAIM=false"
    )


if __name__ == "__main__":
    main()
