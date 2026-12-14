"""Neutral layout geometry. All coordinates are integers in database units (dbu)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator


class Layer(BaseModel):
    layer: int
    datatype: int = 0


class Point(BaseModel):
    x: int
    y: int


class Box(BaseModel):
    kind: Literal["box"] = "box"
    layer: Layer
    x1: int
    y1: int
    x2: int
    y2: int

    def normalized(self) -> Box:
        return Box(
            layer=self.layer,
            x1=min(self.x1, self.x2),
            y1=min(self.y1, self.y2),
            x2=max(self.x1, self.x2),
            y2=max(self.y1, self.y2),
        )


class Polygon(BaseModel):
    kind: Literal["polygon"] = "polygon"
    layer: Layer
    points: list[Point]

    @field_validator("points")
    @classmethod
    def _min_points(cls, v: list[Point]) -> list[Point]:
        if len(v) < 3:
            raise ValueError("polygon needs at least 3 points")
        return v


class Path(BaseModel):
    kind: Literal["path"] = "path"
    layer: Layer
    points: list[Point]
    width: int = Field(gt=0)

    @field_validator("points")
    @classmethod
    def _min_points(cls, v: list[Point]) -> list[Point]:
        if len(v) < 2:
            raise ValueError("path needs at least 2 points")
        return v


class Label(BaseModel):
    kind: Literal["label"] = "label"
    layer: Layer
    text: str
    x: int
    y: int


Shape = Annotated[Box | Polygon | Path | Label, Field(discriminator="kind")]


class Transform(BaseModel):
    """Manhattan transform: optional mirror about the x axis, then rotation, then shift."""

    dx: int = 0
    dy: int = 0
    rotation: Literal[0, 90, 180, 270] = 0
    mirror_x: bool = False

    def apply(self, x: int, y: int) -> tuple[int, int]:
        if self.mirror_x:
            y = -y
        for _ in range(self.rotation // 90):
            x, y = -y, x
        return x + self.dx, y + self.dy


class Instance(BaseModel):
    cell: str
    name: str | None = None
    transform: Transform = Field(default_factory=Transform)


class Geometry(BaseModel):
    """One cell: shapes plus instances of other cells."""

    cell: str
    dbu_per_um: int = 1000
    shapes: list[Shape] = Field(default_factory=list)
    instances: list[Instance] = Field(default_factory=list)
