"""Plain-language CIHI indicator definitions for the explanation route."""
import re
from dataclasses import dataclass

from .cihi import ANTIPSYCHOTICS, FALLS


@dataclass(frozen=True)
class ExplanationRequest:
    metric: str | None
    inferred: bool
    other_metric: str | None = None
    followup: str = ""


@dataclass(frozen=True)
class Definition:
    title: str
    meaning: str

    @property
    def url(self) -> str:
        return "https://www.cihi.ca/en/indicators/" + self.title.lower().replace(" ", "-")


WORSENED_FUNCTION = "Worsened Physical Functioning in Long-Term Care"
IMPROVED_FUNCTION = "Improved Physical Functioning in Long-Term Care"
FUNCTION_PAIR = (IMPROVED_FUNCTION.casefold(), WORSENED_FUNCTION.casefold())
_definitions = (
    Definition(WORSENED_FUNCTION,
               "This measure looks at how many residents needed more help getting around or moving from "
               "one surface to another between assessments, such as moving from a bed to a chair. "
               "It also includes residents who already needed full help with these activities and still did."),
    Definition(IMPROVED_FUNCTION,
               "This measure counts residents who became more independent in moving around or transferring, "
               "as well as those who continued to do these activities without help."),
    Definition(FALLS, "This measure counts residents who had at least one fall in the 30 days before their assessment."),
    Definition(ANTIPSYCHOTICS, "This measure looks at antipsychotic use among assessed residents without a "
               "psychosis diagnosis. A person's care team can explain why that person received a medication."),
    Definition("Experiencing Pain in Long-Term Care", "This measure counts residents who experienced moderate "
               "pain every day or very severe pain at any frequency."),
    Definition("Experiencing Worsened Pain in Long-Term Care", "This measure counts residents whose pain "
               "got worse between assessments."),
    Definition("Worsened Pressure Ulcer in Long-Term Care", "This measure counts residents whose assessment "
               "showed a stage 2 to 4 pressure sore that had gotten worse since the previous assessment."),
    Definition("Restraint Use in Long-Term Care", "This measure counts residents who experienced physical "
               "restraint every day during the assessment period."),
    Definition("Worsened Depressive Mood in Long-Term Care", "This measure counts residents whose assessments "
               "showed worsening symptoms of depression."),
    Definition("New Long-Term Care Residents Who Potentially Could Have Been Cared for at Home",
               "This measure counts new residents whose assessed needs resembled those of people living "
               "at home with formal support."),
)
_metric_names = {FALLS: "falls rate", ANTIPSYCHOTICS: "antipsychotic use rate"}
DEFINITIONS = {_metric_names.get(d.title, d.title.casefold()): d for d in _definitions}

# Cues for families who use everyday language in place of a dashboard label.
_cues = {
    WORSENED_FUNCTION.casefold(): r"weaker|less mobile|lost mobility|mobility (?:declined|got worse)",
    "falls rate": r"falls?",
    "antipsychotic use rate": r"antipsychotics?",
    "experiencing worsened pain in long-term care": r"worsened pain|worsening pain|pain got worse",
    "worsened depressive mood in long-term care": r"worsening mood|worsened mood|mood got worse",
    "worsened pressure ulcer in long-term care": r"pressure sores?|pressure ulcers?",
    "restraint use in long-term care": r"restraints?",
}


def explanation_request(question: str, metrics: tuple[str, ...]) -> ExplanationRequest | None:
    text = " ".join(question.casefold().split())
    explanatory = re.search(r"\b(explain|describe|interpret|means?|meaning|say about|plain language)\b", text)
    asking_about_scope = (re.search(r"\b(mother|father|relative|individual|one resident|whole home)\b", text)
                          and re.search(r"\b(tell|apply|represent|describe|only|specifically)\b", text))
    if not (explanatory or asking_about_scope):
        return None
    if re.search(r"\b(trend|net change|correlation|relationship|variation|variability)\b", text):
        return None
    named = []
    inferred = []
    for metric in metrics:
        definition = DEFINITIONS.get(metric)
        if definition is None:
            continue
        short_title = definition.title.casefold().removesuffix(" in long-term care")
        if metric in text or short_title in text:
            named.append(metric)
        elif metric in _cues and re.search(r"\b(?:" + _cues[metric] + r")\b", text):
            inferred.append(metric)
    matches = named + inferred
    if len(matches) == 1:
        return ExplanationRequest(matches[0], inferred=not named)
    if len(matches) > 1:
        raise ValueError("Which indicator should I explain to the family? " + ", ".join(matches) + ".")
    if "worsened" in text:
        choices = [metric for metric in metrics if "worsened" in metric]
        if choices:
            raise ValueError("Which ‘worsened’ indicator is on the report? " + ", ".join(choices) + ".")
    if asking_about_scope:
        return ExplanationRequest(None, inferred=False)
    return None


RESIDENT_SCOPE = (
    "A home's published rate describes the group of residents assessed at that home. To find out "
    "how one resident is doing, you can ask the "
    "care team to review your family member's own assessments with you."
)


def explain(request: ExplanationRequest, definition: Definition) -> str:
    heading = (f"If the indicator on the report is “{definition.title}”, you could say this to the family."
               if request.inferred else f"Here is a way to explain “{definition.title}” to the family.")
    return (
        f"{heading}\n\n“{definition.meaning} A home's rate summarizes the residents assessed there. "
        "It cannot tell us whether moving here caused a change or what happened to your family member. "
        "For that, we can look together at their own assessments and discuss what has changed.”\n\n"
        "For this home's number, check its reported rate and fiscal year. CIHI adjusts the rate for "
        "differences among residents.\n"
        f"CIHI indicator definition — {definition.url}"
    )


def functioning_explanation() -> str:
    improved, worsened = (DEFINITIONS[m] for m in FUNCTION_PAIR)
    return (
        "Both rates can rise in the same year. The improved indicator includes residents who gained "
        "independence in transferring or moving around, and those who stayed fully independent. "
        "The worsened indicator includes residents who lost independence and those who continued to "
        "need full assistance. Residents who continued to need the same partial assistance can fall "
        "into neither group, so the rates do not have to add up to 100%. An increase in both published "
        "rates, by itself, gives no reason to conclude the data are wrong.\n"
        f"CIHI definitions — {improved.url} and {worsened.url}"
    )
