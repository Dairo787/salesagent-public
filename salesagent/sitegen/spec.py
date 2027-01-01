"""Data shapes for site generation.

Profile  = what we know about a business (input, facts only).
SiteSpec = Profile content + every design decision (output of compose, input of render).
Editing a site means editing its SiteSpec and rendering again.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

SPEC_VERSION = 1


class Image(BaseModel):
    id: str
    src: str
    # Optional URL pattern with "{w}" for responsive sizes, e.g. ".../img-{w}.webp".
    src_template: Optional[str] = None
    w: int = 0  # 0 = unknown
    h: int = 0
    alt: str = ""
    focal: tuple[float, float] = (0.5, 0.5)  # x, y in 0..1
    quality: float = 0.7  # 0..1, from asset analysis
    kind: Literal["work", "interior", "person", "detail"] = "work"
    source: str = ""  # where the photo came from
    credit: str = ""

    @property
    def ratio(self) -> float:
        return self.w / self.h if self.w and self.h else 1.0


class Service(BaseModel):
    name: str
    description: str = ""
    price: str = ""  # already formatted, e.g. "450 kr."; empty = not known
    duration: str = ""
    group: str = ""
    example: bool = False  # a usual treatment for the trade, shown in demos only and marked as an example


class Review(BaseModel):
    text: str
    author: str
    source: str  # e.g. "Google"
    url: str = ""


class Hours(BaseModel):
    day: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    open: str = ""
    close: str = ""
    closed: bool = False


class Business(BaseModel):
    name: str
    handle: str = ""  # Instagram username, no "@"
    industry: str = "generic"
    lang: str = "en"
    city: str = ""
    address: str = ""
    phone: str = ""
    whatsapp: str = ""  # digits only, international format
    email: str = ""
    booking_url: str = ""
    founded: str = ""
    rating: str = ""  # e.g. "4.9"; shown only with rating_source
    rating_count: str = ""
    rating_source: str = ""
    rating_url: str = ""


class Texts(BaseModel):
    tagline: str = ""
    intro: str = ""
    about: str = ""


class Profile(BaseModel):
    """Input to compose(). Every field except the name may be missing."""

    business: Business
    texts: Texts = Field(default_factory=Texts)
    services: list[Service] = Field(default_factory=list)
    images: list[Image] = Field(default_factory=list)
    reviews: list[Review] = Field(default_factory=list)
    hours: list[Hours] = Field(default_factory=list)
    team: list[str] = Field(default_factory=list)  # first names of the barbers, from the owner
    accent: str = ""  # brand colour as #rrggbb, if known
    # Optional pins that override the composer, e.g. {"palette": "noir", "hero": "cover"}.
    design: dict[str, str] = Field(default_factory=dict)
    sample: bool = False  # True = fictional business used to develop the design system


class Design(BaseModel):
    theme: str
    palette: str
    voice: str
    shape: str
    arrangement: str
    heads: str
    index: str
    colors: dict[str, str]  # resolved CSS colour roles


class Section(BaseModel):
    type: str
    variant: str
    props: dict[str, Any] = Field(default_factory=dict)


class Action(BaseModel):
    kind: Literal["form", "url", "whatsapp", "instagram", "phone", "email"]
    href: str


class Demo(BaseModel):
    claim_url: str = ""
    expires: str = ""  # ISO date


class SiteSpec(BaseModel):
    version: int = SPEC_VERSION
    slug: str
    url: str = ""  # public address of the page; link previews (Instagram, Messenger) need absolute URLs
    og_image: str = ""  # 1200x630 JPEG next to the page, for link previews
    mode: Literal["demo", "live"] = "demo"
    sample: bool = False
    demo: Demo = Field(default_factory=Demo)
    business: Business
    texts: Texts
    services: list[Service]
    images: list[Image]
    reviews: list[Review]
    hours: list[Hours]
    team: list[str] = Field(default_factory=list)  # real names; empty in a demo, which shows example barbers
    action: Optional[Action] = None  # the main booking button
    alt_action: Optional[Action] = None  # the business's own channel, shown beside the form
    booking_endpoint: str = ""  # where the live booking form posts; empty = no live form
    design: Design
    sections: list[Section]

    def image(self, image_id: str) -> Optional[Image]:
        return next((i for i in self.images if i.id == image_id), None)
