"""Pydantic request/response models (OpenAPI is served at /docs)."""
from __future__ import annotations

import math

from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody


# ------------------------------------------------------------------ inventory
class Product(BaseModel):
    product_id: str
    product_name: str
    category: Optional[str] = None
    stock_qty: int
    unit: str = "ea"
    barcode: Optional[str] = None
    qr_value: Optional[str] = None
    lot_no: Optional[str] = None
    expiration_date: Optional[str] = None
    location: Optional[str] = None
    low_stock_threshold: Optional[int] = None
    is_demo: bool = False
    updated_at: str


class ProductList(BaseModel):
    items: list[Product]
    count: int


class Transaction(BaseModel):
    id: int
    product_id: str
    tx_type: str
    quantity_delta: int
    stock_before: int
    stock_after: int
    idempotency_key: Optional[str] = None
    source: str
    client_timestamp: Optional[str] = None
    note: Optional[str] = None
    created_at: str


class TransactionList(BaseModel):
    items: list[Transaction]
    count: int


class UseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: str = Field(min_length=1, max_length=128)
    quantity: int = Field(default=1, ge=1, le=1000)
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.:\-]+$")
    confirmed: bool = Field(description="Must be true. The client sends true only after the user confirmed on the HUD.")
    client_timestamp: Optional[str] = Field(default=None, max_length=64)
    source: str = Field(default="api", max_length=32)
    note: Optional[str] = Field(default=None, max_length=200)


class UseResponse(BaseModel):
    product: Product
    transaction: Transaction
    replayed: bool = Field(description="true when the same idempotency_key was already applied; no second decrement happened")


class OperationStatus(BaseModel):
    idempotency_key: str
    applied: bool
    transaction: Optional[Transaction] = None
    product: Optional[Product] = None


class ResolveCodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=512)
    code_type: Literal["auto", "qr", "barcode"] = "auto"


class ResolveResult(BaseModel):
    status: Literal["matched", "candidates", "unrecognized"]
    product: Optional[Product] = None
    candidates: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    message: str = ""
    candidate_source: Optional[str] = None  # ocr | vision when status == candidates


class ParseCommandRequest(BaseModel):
    text: str = Field(min_length=1, max_length=300)


class ParsedCommand(BaseModel):
    intent: Literal["query_stock", "use", "confirm", "cancel", "unknown"]
    quantity: Optional[int] = None
    product: Optional[Product] = None
    candidates: list[dict[str, Any]] = []
    requires_confirmation: bool
    text: str
    note: str = "Parsed command only. No stock was changed; the client must show a confirmation and call /use."


class ImportPreview(BaseModel):
    batch_id: str
    filename: str
    file_sha256: str
    row_count: int
    valid_rows: int
    error_count: int
    warning_count: int
    errors: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    rows: list[dict[str, Any]]
    column_mapping: dict[str, str]


class ImportCommitRequest(BaseModel):
    batch_id: str
    mode: Literal["seed", "adjust", "metadata"] = Field(
        description="seed: create new products only, never touch existing stock. "
        "adjust: create new products and set existing stock to the file value (recorded as an 'adjust' transaction). "
        "metadata: update names/codes/lot/location only; stock untouched."
    )
    skip_invalid_rows: bool = False


# ------------------------------------------------------------------ meals
class Region(BaseModel):
    """bbox: x,y,w,h ; polygon: points=[[x,y],...] — pixel coordinates of the original photo."""
    model_config = ConfigDict(extra="forbid")

    type: Literal["bbox", "polygon"]
    x: Optional[float] = None
    y: Optional[float] = None
    w: Optional[float] = None
    h: Optional[float] = None
    points: Optional[list[list[float]]] = None

    @field_validator("points")
    @classmethod
    def _points(cls, value):
        if value is not None:
            if len(value) < 3 or any(len(p) != 2 for p in value):
                raise ValueError("polygon needs >= 3 [x, y] points")
            if len(value) > MAX_POLYGON_POINTS:
                raise ValueError(f"polygon has more than {MAX_POLYGON_POINTS} points")
        return value

    @model_validator(mode="after")
    def _shape(self):
        """Independent review round 4: a bbox without w/h, a polygon without points, NaN / Infinity or 1e308 were
        stored and later made analyze (and even GET of the session) fail with HTTP 500. Reject them here (422)."""
        nums = [v for v in (self.x, self.y, self.w, self.h) if v is not None] + [c for p in self.points or [] for c in p]
        if any(not math.isfinite(v) or abs(v) > MAX_COORD for v in nums):
            raise ValueError(f"coordinates must be finite numbers within ±{MAX_COORD:g} px")
        if self.type == "bbox":
            if None in (self.x, self.y, self.w, self.h) or self.points is not None:
                raise ValueError("bbox needs x, y, w, h (and no points)")
            if self.w <= 0 or self.h <= 0:
                raise ValueError("bbox w and h must be > 0")
        elif self.points is None or any(v is not None for v in (self.x, self.y, self.w, self.h)):
            raise ValueError("polygon needs points (and no x, y, w, h)")
        return self


MAX_COORD = 20000.0        # far beyond any phone / glasses photo (pixels)
MAX_POLYGON_POINTS = 2000


class MealItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80)
    nutrition_ref_id: Optional[str] = None
    initial_serving_grams: Optional[float] = Field(default=None, gt=0, le=5000)
    serving_source: Optional[Literal["user", "demo_assumption"]] = None
    before_region: Optional[Region] = None
    after_region: Optional[Region] = None
    # Task 2 (additive, optional): provenance of the confirmed label
    recognition_source: Optional[Literal["on_device_vlm", "external_vlm", "manual", "demo"]] = None
    ai_label: Optional[str] = Field(default=None, max_length=80, description="what the model proposed, if any")
    region_source: Optional[str] = Field(default=None, max_length=60)
    recognition_id: Optional[str] = Field(default=None, max_length=64)


class RecognizeFoodsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["on_device_vlm", "external_vlm", "auto"] = Field(
        default="auto", description="on_device_vlm: the glasses send the LanguageModel reply (raw_text) or its error "
        "(device_status); external_vlm/auto: the server calls FOOD_VISION_PROVIDER on the stored before photo")
    raw_text: Optional[str] = Field(default=None, max_length=20000)
    device_status: Optional[Literal["MODEL_UNAVAILABLE", "IMAGE_UNSUPPORTED", "PROMPT_ERROR", "TIMEOUT",
                                    "INVALID_JSON", "REFUSED", "CAMERA_CANCELLED", "UNKNOWN"]] = None
    latency_ms: Optional[int] = Field(default=None, ge=0, le=600000)
    model: Optional[str] = Field(default=None, max_length=60)
    fallback_external: bool = Field(default=True, description="on-device failure -> try the server provider")


class MealItemsRequest(BaseModel):
    items: list[MealItemIn] = Field(min_length=1, max_length=20)


class AnalyzeRequest(BaseModel):
    method: Literal["auto", "manual", "model"] = "auto"
    # positions (0-based) of foods the person confirmed as completely eaten; used only where no food was found in
    # the after photo (an undetected after area is never counted as 100 % eaten on its own)
    confirmed_all_eaten: list[Annotated[int, Field(ge=0, le=99)]] = Field(default_factory=list, max_length=100)


class NutritionRef(BaseModel):
    id: str
    food_name: str
    aliases: list[str] = []
    kcal_per_100g: Optional[float] = None
    carbs_g_per_100g: Optional[float] = None
    protein_g_per_100g: Optional[float] = None
    fat_g_per_100g: Optional[float] = None
    source: str
    source_detail: Optional[str] = None
    is_demo: bool
