from pydantic import JsonValue

from contextgraph import Facts, StepView

REQUIRED = ("horizon", "region", "scenario")
MAX_ATTEMPTS = 2


def current_specs(view: StepView) -> JsonValue:
    """Return the specs the step recorded, else the ones it received."""
    if "specs" in view.values:
        return view.values["specs"]
    return view.received.get("specs")


def specs_settled(view: StepView, facts: Facts) -> bool:
    specs = current_specs(view)
    return isinstance(specs, dict) and all(key in specs for key in REQUIRED)


def specs_incomplete(view: StepView, facts: Facts) -> bool:
    return not specs_settled(view, facts)
