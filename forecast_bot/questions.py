"""Questions as the bot sees them, parsed from the JSON that Metaculus sends."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

BINARY = "binary"
MULTIPLE_CHOICE = "multiple_choice"
NUMERIC = "numeric"
DISCRETE = "discrete"
DATE = "date"
CONTINUOUS = (NUMERIC, DISCRETE, DATE)
SUPPORTED = (BINARY, MULTIPLE_CHOICE, *CONTINUOUS)


@dataclass(frozen=True)
class Question:
    post_id: int
    question_id: int
    type: str
    title: str
    url: str
    description: str = ""
    resolution_criteria: str = ""
    fine_print: str = ""
    unit: str = ""
    options: tuple[str, ...] = ()
    lower: float | None = None
    upper: float | None = None
    # The bounds as the writer set them; on a discrete question they sit half a step inside the ones above.
    nominal_lower: float | None = None
    nominal_upper: float | None = None
    zero_point: float | None = None
    open_lower: bool = False
    open_upper: bool = False
    cdf_size: int = 201
    open_time: datetime | None = None
    close_time: datetime | None = None
    resolve_time: datetime | None = None  # when the answer is due, which in a round is days after the close
    resolution: str | None = None
    already_forecast: bool = False
    tournament: str = ""
    # Backtests only: the moment replayed (default: the open time) and the market price just before it.
    as_of: datetime | None = None
    market_prob: float | None = None
    # Tests only: what the crowd said, in the form Metaculus stores it (for yes/no: the shares of no and yes). It is
    # read for closed questions alone, so that a live forecast can't follow the crowd.
    crowd: tuple[float, ...] | None = None

    @property
    def text(self) -> str:
        """Everything a forecaster should read about the question, in one block."""
        parts = [self.title]
        for label, body in (
            ("Background", self.description),
            ("Resolution criteria", self.resolution_criteria),
            ("Fine print", self.fine_print),
        ):
            if body.strip():
                parts.append(f"{label}:\n{body.strip()}")
        if outcomes := self.outcomes_text():
            parts.append(outcomes)
        return "\n\n".join(parts)

    def outcomes_text(self) -> str:
        """What the answer can be: the options, or the range."""
        if self.options:
            return "Options: " + "; ".join(self.options)
        return self.range_text() if self.type in CONTINUOUS else ""

    def range_text(self) -> str:
        low = self.format_value(self.lower if self.nominal_lower is None else self.nominal_lower, digits=12)
        high = self.format_value(self.upper if self.nominal_upper is None else self.nominal_upper, digits=12)
        unit = f" {self.unit}" if self.unit and self.type != DATE else ""
        below = "can" if self.open_lower else "cannot"
        above = "can" if self.open_upper else "cannot"
        return f"Range: {low} to {high}{unit}. The outcome {below} fall below {low} and {above} fall above {high}."

    def format_value(self, value: float | None, digits: int = 6) -> str:
        """A value as people write it: 150,000,000 and never 1.5e+08, because a model copies what it sees."""
        if value is None:
            return "?"
        if self.type == DATE:
            return datetime.fromtimestamp(value, tz=UTC).strftime("%Y-%m-%d")
        return f"{Decimal(f'{value:.{digits}g}'):,f}"


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def parse_post(post: dict, site_url: str, tournament: str = "", crowd: bool = False) -> list[Question]:
    """The forecastable questions in one post: one for a plain post, one per subquestion for a group."""
    url = f"{site_url}/questions/{post['id']}/"
    if post.get("question"):
        title = post.get("title") or post["question"].get("title", "")
        return _parsed([(post["question"], title)], post, url, tournament, {}, crowd)
    group = post.get("group_of_questions")
    if group:
        shared = {key: group.get(key) or "" for key in ("description", "resolution_criteria", "fine_print")}
        members = [
            (sub, f"{post.get('title', '')} ({sub.get('label') or sub.get('title', '')})")
            for sub in group.get("questions", [])
        ]
        return _parsed(members, post, url, tournament, shared, crowd)
    return []


def _crowd(raw: dict) -> tuple[float, ...] | None:
    """The last joint forecast, if Metaculus shows one."""
    methods = raw.get("aggregations") or {}
    for name in (raw.get("default_aggregation_method"), "recency_weighted", "unweighted", "single_aggregation"):
        method = methods.get(name) or {}
        history = method.get("history") or []
        latest = method.get("latest") or (history[-1] if history else None) or {}
        values = latest.get("forecast_values")
        if isinstance(values, list) and values and all(isinstance(v, int | float) for v in values):
            return tuple(float(v) for v in values)
    return None


def _over(raw: dict, post: dict) -> bool:
    """Whether a question takes no more forecasts."""
    close = parse_time(raw.get("scheduled_close_time") or post.get("scheduled_close_time"))
    return raw.get("resolution") is not None or (close is not None and close <= datetime.now(UTC))


def _parsed(members, post, url, tournament, shared, crowd) -> list[Question]:
    questions = []
    for raw, title in members:
        if raw.get("type") not in SUPPORTED:
            continue
        scaling = raw.get("scaling") or {}
        inbound = scaling.get("inbound_outcome_count") or raw.get("inbound_outcome_count")
        questions.append(
            Question(
                post_id=int(post["id"]),
                question_id=int(raw["id"]),
                type=raw["type"],
                title=title,
                url=url,
                description=raw.get("description") or shared.get("description", ""),
                resolution_criteria=raw.get("resolution_criteria") or shared.get("resolution_criteria", ""),
                fine_print=raw.get("fine_print") or shared.get("fine_print", ""),
                unit=raw.get("unit") or "",
                options=tuple(raw.get("options") or ()),
                lower=scaling.get("range_min"),
                upper=scaling.get("range_max"),
                nominal_lower=scaling.get("nominal_min"),
                nominal_upper=scaling.get("nominal_max"),
                zero_point=scaling.get("zero_point"),
                open_lower=bool(scaling.get("open_lower_bound", raw.get("open_lower_bound"))),
                open_upper=bool(scaling.get("open_upper_bound", raw.get("open_upper_bound"))),
                cdf_size=int(inbound) + 1 if inbound else 201,
                open_time=parse_time(raw.get("open_time") or post.get("open_time")),
                close_time=parse_time(raw.get("scheduled_close_time") or post.get("scheduled_close_time")),
                resolve_time=parse_time(raw.get("scheduled_resolve_time") or post.get("scheduled_resolve_time")),
                resolution=None if raw.get("resolution") is None else str(raw["resolution"]),
                already_forecast=bool((raw.get("my_forecasts") or {}).get("latest")),
                tournament=tournament,
                crowd=_crowd(raw) if crowd and _over(raw, post) else None,
            )
        )
    return questions
