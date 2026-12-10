"""Export the pinned Depth Anything V2 Small checkpoint for the offline worker.

The input directory contains model.safetensors and config.json from
depth-anything/Depth-Anything-V2-Small-hf at 5426e4f0f36572d16453bbda7a8389317b1bef99.
Use torch 2.15.0, transformers 4.57.6, and onnx 1.23.2 to build the tested graph.
"""

from argparse import ArgumentParser
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MethodType

import onnx
import torch
from torch.nn import functional as F
from transformers import AutoModelForDepthEstimation


_SOURCE_DIGESTS = {
    "config.json": "c56698d3643dde1f83ea2212759e6b31a22b8f827246a36dd007ee8a22b3ff75",
    "model.safetensors": "3152477ce0d8d6978d76b995120de97cb5b928701fd0f817769f59e249a16b70",
}


class Wrapper(torch.nn.Module):
    def __init__(self, core):
        super().__init__()
        self.core = core

    def forward(self, pixels):
        return self.core(pixels).predicted_depth


def dynamic_head(self, hidden_states, patch_height, patch_width):
    """Keep output height and width symbolic during legacy ONNX tracing."""
    depth = self.conv1(hidden_states[self.head_in_index])
    depth = F.interpolate(
        depth, (patch_height * self.patch_size, patch_width * self.patch_size),
        mode="bilinear", align_corners=True,
    )
    depth = self.conv3(self.activation1(self.conv2(depth)))
    return (self.activation2(depth) * self.max_depth).squeeze(1)


def dynamic_fusion(self, hidden_state, residual=None, size=None):
    """Use a symbolic resize even when a trace example already matches the residual."""
    if residual is not None:
        residual = F.interpolate(residual, size=hidden_state.shape[-2:], mode="bilinear", align_corners=False)
        hidden_state = hidden_state + self.residual_layer1(residual)
    hidden_state = self.residual_layer2(hidden_state)
    resize = {"scale_factor": 2} if size is None else {"size": size}
    return self.projection(F.interpolate(hidden_state, **resize, mode="bilinear", align_corners=True))


def export(weights: Path, output: Path) -> None:
    for name, expected in _SOURCE_DIGESTS.items():
        with (weights / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"{name} does not match the pinned checkpoint.")
    torch.set_num_threads(4)
    model = AutoModelForDepthEstimation.from_pretrained(weights, local_files_only=True).eval()
    model.head.forward = MethodType(dynamic_head, model.head)
    for layer in model.neck.fusion_stage.layers:
        layer.forward = MethodType(dynamic_fusion, layer)

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        path = Path(temporary) / "depth-dynamic.onnx"
        torch.onnx.export(
            Wrapper(model).eval(), (torch.zeros((1, 3, 518, 924)),), path,
            input_names=["pixel_values"], output_names=["predicted_depth"],
            opset_version=17, dynamo=False,
            dynamic_axes={
                "pixel_values": {2: "height", 3: "width"},
                "predicted_depth": {1: "height", 2: "width"},
            },
        )
        onnx.checker.check_model(str(path), full_check=True)
        path.replace(output)
    with output.open("rb") as stream:
        print(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {output}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("weights", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.weights, args.output)
