"""MCP schemas for the original-version document reading tools."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer
from typing_extensions import NotRequired, TypedDict


class NumberScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["page", "section", "slide"]
    start: Annotated[int, Field(strict=True, ge=1, le=1048576)]
    end: Annotated[int, Field(strict=True, ge=1, le=1048576)] | None = None


class SheetScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["sheet"]
    name: Annotated[str, Field(min_length=1, max_length=255)]


Scope = Annotated[NumberScope | SheetScope, Field(discriminator="kind")]


class Coverage(TypedDict):
    engine: str
    text: Literal["complete", "partial", "unsupported"]
    table: Literal["complete", "partial", "unsupported"]
    image: Literal["complete", "partial", "unsupported"]
    diagram: Literal["complete", "partial", "unsupported"]
    scopes: list[Literal["page", "section", "slide", "sheet"]]
    note: str


class Position(TypedDict):
    order: int
    source: dict[str, object]


class Reference(TypedDict):
    id: str
    sha256: str
    position: Position


class Cell(TypedDict):
    address: str
    row: int
    column: int
    value: object
    display: str | None
    display_status: NotRequired[str]
    formula: NotRequired[str | None]
    raw_value: NotRequired[str | None]
    value_type: NotRequired[str | None]
    number_format: NotRequired[str | None]
    row_span: NotRequired[int]
    column_span: NotRequired[int]
    merged_into: NotRequired[str]
    covered: NotRequired[bool]


class BlockData(TypedDict, total=False):
    text: str
    evidence: str
    style: str
    level: int | str | None
    list_id: str | None
    cells: list[Cell]
    row_count: int
    merges: list[dict[str, object]]
    header_rows: list[int]
    table_headers: list[dict[str, object]]
    header_support: str
    structure_support: str
    media_type: str
    width: int
    height: int
    byte_length: int
    asset_sha256: str
    alt_text: str | None
    title: str | None
    caption: str | None
    confirmed_labels: list[str]
    nodes: list[dict[str, object]]
    edges: list[dict[str, object]]
    relationship_support: str
    content_type: str
    reason: str


class DocumentBlock(Reference):
    kind: Literal["paragraph", "heading", "list_item", "table", "image", "diagram", "unreadable"]
    data: BlockData


class TextLocation(TypedDict):
    id: str
    position: Position
    start: int
    end: int


class SnapshotPage(BaseModel):
    schema_version: Literal[1]
    document_id: int
    version_id: int
    extension: str
    coverage: Coverage
    total_blocks: int
    selected_blocks: int
    next_cursor: str | None
    blocks: list[DocumentBlock] | None = None
    image_refs: dict[str, str] | None = None
    text: str | None = None
    encoding: Literal["utf-8"] | None = None
    locations: list[TextLocation] | None = None

    @model_serializer(mode="wrap")
    def omit_unrequested_fields(self, serialize):
        return {key: value for key, value in serialize(self).items() if key in self.model_fields_set}


class BlockOperation(TypedDict):
    op: Literal["add", "remove", "update", "move"]
    before: Reference | None
    after: Reference | None
    reinsert: bool
    reading_order_changed: bool
    placement_changed: bool
    block: NotRequired[DocumentBlock]
    context: NotRequired[dict[str, dict[str, str | None] | None]]


class OrderRange(TypedDict):
    start: int
    end: int


class Resync(TypedDict):
    op: Literal["resync"]
    side: Literal["before", "after"]
    range: OrderRange
    reason: Literal["ambiguous_repeated_content"]


class DeltaPage(BaseModel):
    schema_version: Literal[1]
    document_id: int
    base_version_id: int
    target_version_id: int
    base_coverage: Coverage
    target_coverage: Coverage
    base_blocks: int
    target_blocks: int
    operations: list[BlockOperation | Resync]
    image_refs: dict[str, str]
    next_cursor: str | None
