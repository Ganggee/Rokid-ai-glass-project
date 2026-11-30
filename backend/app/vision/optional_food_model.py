"""Optional open-source segmentation plugin (FOOD_MODEL_PLUGIN = sam2 | foodsam).

Neither model is installed by default: both need PyTorch (SAM 2: torch>=2.5.1,
python>=3.10, CUDA kernel build recommended) and separately downloaded weights.
When unavailable the analysis falls back to the OpenCV baseline and says so.

* sam2   — facebookresearch/sam2 (Apache-2.0 code + checkpoints). Class-agnostic
           masks only: it does not tell which food is which, so labels still come
           from the user or a separate classifier.
* foodsam — jamesjg/FoodSAM (Apache-2.0). Combines SAM with a FoodSeg103 semantic
           segmenter; old mmcv/torch stack, run as a separate experiment (see
           docs/open-source-evaluation.md), not inside this API process.
"""
from __future__ import annotations

import importlib.util
import os
from typing import Any

import numpy as np


class Sam2Plugin:
    name = "sam2"

    def __init__(self) -> None:
        self.checkpoint = os.environ.get("SAM2_CHECKPOINT", "checkpoints/sam2.1_hiera_small.pt")
        self.config = os.environ.get("SAM2_CONFIG", "configs/sam2.1/sam2.1_hiera_s.yaml")
        self._generator = None

    def available(self) -> tuple[bool, str]:
        if importlib.util.find_spec("torch") is None:
            return False, "torch not installed"
        if importlib.util.find_spec("sam2") is None:
            return False, "sam2 package not installed (pip install -e facebookresearch/sam2)"
        if not os.path.isfile(self.checkpoint):
            return False, f"checkpoint not found: {self.checkpoint}"
        return True, "ok"

    def masks(self, image_bgr: np.ndarray) -> list[dict[str, Any]]:  # pragma: no cover - needs weights
        if self._generator is None:
            import torch  # noqa: F401
            from sam2.automatic_mask_generator import SAM2AutomaticMaskGenerator
            from sam2.build_sam import build_sam2

            device = "cuda" if __import__("torch").cuda.is_available() else "cpu"
            self._generator = SAM2AutomaticMaskGenerator(build_sam2(self.config, self.checkpoint, device=device))
        rgb = image_bgr[..., ::-1].copy()
        return [{"mask": m["segmentation"], "label": None, "score": float(m.get("predicted_iou", 0))}
                for m in self._generator.generate(rgb)]


class FoodSamPlugin:
    name = "foodsam"

    def available(self) -> tuple[bool, str]:
        return False, "FoodSAM runs as an external experiment (old mmcv stack); not wired into the API process"

    def masks(self, image_bgr: np.ndarray) -> list[dict[str, Any]]:  # pragma: no cover
        raise RuntimeError("not available")


def get_plugin(name: str):
    if name == "sam2":
        return Sam2Plugin()
    if name == "foodsam":
        return FoodSamPlugin()
    return None


def plugin_status(name: str) -> dict[str, Any]:
    plugin = get_plugin(name)
    if plugin is None:
        return {"plugin": "none", "available": False, "reason": "FOOD_MODEL_PLUGIN=none"}
    ok, reason = plugin.available()
    return {"plugin": plugin.name, "available": ok, "reason": reason}


def measure_with_plugin(before_masks: list[dict[str, Any]], after_masks: list[dict[str, Any]], region_mask: np.ndarray,
                        name: str, scale: float):
    """Area of the model mask that covers the region in the before photo, and of the after-photo mask that overlaps
    it (photos already aligned). Returns None when the model found nothing in the region (caller falls back)."""
    from .interfaces import RegionMeasurement

    best_b, best_bi = None, 0
    for m in before_masks:
        inter = int((m["mask"] & region_mask).sum())
        if inter > best_bi:
            best_b, best_bi = m["mask"], inter
    if best_b is None or best_bi < 400:
        return None
    food_b = best_b & region_mask
    best_ai, food_a = 0, None
    for m in after_masks:
        inter = int((m["mask"] & food_b).sum())
        if inter > best_ai:
            best_ai, food_a = inter, m["mask"] & region_mask
    inv = 1.0 / (scale * scale)
    b_px = float(food_b.sum())
    if food_a is None:
        # no after mask is NOT "0 px left": the food may be eaten or the model may have missed it -> unknown
        return RegionMeasurement(b_px * inv, None, f"model_mask_{name}",
                                 ["after_food_mask_not_detected (model found no matching mask in the after photo)"])
    return RegionMeasurement(b_px * inv, float(food_a.sum()) * inv, f"model_mask_{name}", [])
