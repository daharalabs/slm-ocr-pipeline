"""The weights of each **recogniser** on the Volume ``slm-ocr-weights`` (C57):
which files a revision has, and the marker that says a copy of them was checked.

Task 4.2's download writes every file of a manifest under
``/<repository>/<revision>/``, checking each, and the marker last. An **engine**
checks only the marker before it starts: hashing every file would cost GPU time
at each cold start.

The standard library only: it runs inside an engine's container, on the image's
own Python (C58).
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

VOLUME_NAME = "slm-ocr-weights"
MARKER = ".manifest-sha256"
"""The name of the marker in a revision's directory."""


class WeightsError(Exception):
    """A copy of the weights that must not be served. The message says why."""


@dataclass(frozen=True)
class WeightFile:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Manifest:
    """The files of one recogniser at one commit of its repository on the
    Hugging Face Hub, those an engine reads."""

    repository: str
    revision: str
    files: tuple[WeightFile, ...]
    """Sorted by name."""

    @property
    def directory(self) -> PurePosixPath:
        """Where the files are, from the root of the Volume."""
        return PurePosixPath(self.repository, self.revision)

    @property
    def marker(self) -> str:
        """The content of the marker of a checked copy: the SHA-256 of this
        manifest as canonical JSON, and a newline."""
        content = {
            "repository": self.repository,
            "revision": self.revision,
            "files": [[file.name, file.size, file.sha256] for file in self.files],
        }
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest() + "\n"


def check_marker(directory: Path, manifest: Manifest) -> None:
    """Refuse the copy in ``directory`` unless its marker is ``manifest``'s."""
    path = directory / MARKER
    try:
        found = path.read_bytes()
    except FileNotFoundError:
        raise WeightsError(
            f"there is no marker in {directory}: the weights of "
            f"{manifest.repository} at {manifest.revision} were not downloaded and "
            "checked (just modal-weights)"
        ) from None
    if found != manifest.marker.encode():
        raise WeightsError(
            f"the marker in {directory} names another manifest than that of "
            f"{manifest.repository} at {manifest.revision}"
        )


# Sizes, and the SHA-256 of the large files, are the Hugging Face API's at the
# revision (2026-12-26); the SHA-256 of each other file was computed from the
# file at that revision, whose Git blob ID matched the API's. The repository's
# card, .gitattributes, its licence file and evaluation results are left out.
GLM_OCR = Manifest(
    repository="zai-org/GLM-OCR",
    revision="2e85a62840ccac27daa451df36c736c4636b8628",
    files=(
        WeightFile(
            "chat_template.jinja",
            4_606,
            "062e7ee4cc8defa88a5938b5d456dc60366ffd80647f918946ee747bf09ddc7c",
        ),
        WeightFile(
            "config.json",
            1_737,
            "ad537817b2becde827cbb23569a1dd83a352ee64cc34ce751a4ef000ecce4b5f",
        ),
        WeightFile(
            "generation_config.json",
            165,
            "4e2a3412f65b2a21d315d928986c55723d3e60dfb92c3982a5b9fd56835b0aa5",
        ),
        WeightFile(
            "model.safetensors",
            2_650_579_464,
            "a16eb0de98d199293371c560f95f83130d2a2c9612449df16839f08ff9498815",
        ),
        WeightFile(
            "preprocessor_config.json",
            367,
            "02cc50c36240882ae35e8cd4077a25a379664108185d728d261cb785aefeccff",
        ),
        WeightFile(
            "processor_config.json",
            1_334,
            "a56fbd559186fefd6c22a3acc6a393a18a9fe52c264692a122a143d24042112b",
        ),
        WeightFile(
            "tokenizer.json",
            6_838_609,
            "aa0fd058c73a5718bb191f6672dc16d122ee0147b20c123d1726514298f9968a",
        ),
        WeightFile(
            "tokenizer_config.json",
            1_138,
            "95abd49942be9cdc6e2653528aed7b4c1cb9e180828421d3488ab38da3057016",
        ),
    ),
)

QWEN3_5_4B = Manifest(
    repository="Qwen/Qwen3.5-4B",
    revision="851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a",
    files=(
        WeightFile(
            "chat_template.jinja",
            7_756,
            "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715",
        ),
        WeightFile(
            "config.json",
            3_161,
            "ddc63e1c717afa86c865bb5e01313d89d72bb53b97ad4a8a03ba8510c0621670",
        ),
        WeightFile(
            "merges.txt",
            3_353_259,
            "a9d356d7bdf1ef4949e3e748e95b8e10ad9d4e2e838eddc38a0a7b6b94d1db8d",
        ),
        WeightFile(
            "model.safetensors-00001-of-00002.safetensors",
            5_329_398_688,
            "26a93f066e1916adb13453dae5a0c707c0fbc71299ed98779571a907b8e74c61",
        ),
        WeightFile(
            "model.safetensors-00002-of-00002.safetensors",
            3_990_429_408,
            "cb544bd9bfae93dc59b0f22b292f5933573854a7f9b97835c67060d7d910e188",
        ),
        WeightFile(
            "model.safetensors.index.json",
            76_196,
            "cf3f798ee02ba45f9622aa8892a47369ab667d0afbf154ee7c2212de42e6302d",
        ),
        WeightFile(
            "preprocessor_config.json",
            390,
            "27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516",
        ),
        WeightFile(
            "tokenizer.json",
            12_807_982,
            "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42",
        ),
        WeightFile(
            "tokenizer_config.json",
            16_710,
            "316230d6a809701f4db5ea8f8fc862bc3a6f3229c937c174e674ff3ca0a64ac8",
        ),
        WeightFile(
            "video_preprocessor_config.json",
            385,
            "7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13",
        ),
        WeightFile(
            "vocab.json",
            6_722_759,
            "ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003",
        ),
    ),
)
