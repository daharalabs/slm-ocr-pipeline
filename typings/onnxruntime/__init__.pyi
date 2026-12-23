# The calls slm_ocr.pipeline.layout_onnx makes. ONNX Runtime has no type
# information of its own.
from collections.abc import Mapping, Sequence

import numpy as np
from numpy.typing import NDArray

class SessionOptions:
    intra_op_num_threads: int

class NodeArg:
    @property
    def name(self) -> str: ...

class InferenceSession:
    def __init__(
        self,
        path_or_bytes: str,
        sess_options: SessionOptions | None = ...,
        providers: Sequence[str] | None = ...,
    ) -> None: ...
    def get_outputs(self) -> list[NodeArg]: ...
    def run(
        self,
        output_names: Sequence[str],
        input_feed: Mapping[str, NDArray[np.float32]],
    ) -> list[NDArray[np.float32]]: ...

def disable_telemetry_events() -> None: ...
