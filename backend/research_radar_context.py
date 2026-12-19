"""Join two already-published events locally. The link is not a claim about a facility."""
from datetime import timedelta
import re

from .research_radar_feeds import clean_url
from .research_radar_signals import Lead, resolved

REGIONS = {
    # https://docs.cloud.google.com/compute/docs/regions-zones
    "cloud": (r"\bus-east4(?:-[a-z])?\b|\bashburn\b|\bnorthern virginia\b",
              r"\b(?:compute engine|gpu[s]?|gke|google kubernetes engine|virtual machines?|vm[s]?|tpu[s]?)\b"),
    # https://learn.microsoft.com/en-us/azure/reliability/regions-list
    "azure": (r"\beast\s*us(?:\s*2)?\b(?!\s*(?:\d|euap))|\bnorthern virginia\b",
              r"\b(?:virtual machines?|vm[s]?|aks|azure kubernetes service|gpu[s]?|compute)\b"),
}
NEGATED = re.compile(r"\b(?:unaffected|except|unrelated|excluded?|excludes|excluding|no (?:impact|issues?|errors?)|"
                     r"(?:not|never) (?:impacted|affected|experiencing)|without (?:impact|issues?)|test incident|planned maintenance)\b", re.I)


def matches_power(grid: Lead, incident: Lead) -> bool:
    low = ((grid.topic == "grid" and grid.direction == "risk")
           or (grid.topic == "gridDemand" and grid.family.endswith("/low")))
    if (not low or incident.topic not in REGIONS
            or incident.category != "headline" or not incident.sourceUrl
            or clean_url(incident.topic, incident.sourceUrl) != incident.sourceUrl):
        return False
    title = incident.observation
    if resolved(title) or NEGATED.search(title):
        return False
    region, product = REGIONS[incident.topic]
    if not re.search(region, title, re.I) or not re.search(product, title, re.I):
        return False
    # No extrapolation from global incidents. Allow two hours for a delayed public update.
    hours = 6 if grid.level == "priority" or grid.topic == "gridDemand" else 3
    return -timedelta(hours=hours) <= incident.observedAt - grid.observedAt <= timedelta(hours=2)


def links(db, now):
    rows = db.execute("""
        SELECT id,payload FROM radar_event
        WHERE observed BETWEEN ? AND ? AND json_valid(payload) AND
              (((family='grid' OR family LIKE 'gridDemand/%/low') AND
                (closed IS NULL OR reason IN ('normal','expired'))) OR (closed IS NULL AND valid_until>? AND
                                (family LIKE 'cloud/%' OR family LIKE 'azure/%')))
        ORDER BY observed DESC,id DESC LIMIT 100
    """, ((now - timedelta(hours=20)).isoformat(), now.isoformat(), now.isoformat()))
    power, incidents = [], []
    for key, raw in rows:
        try:
            lead = Lead.model_validate_json(raw)
        except (ValueError, RecursionError):
            continue
        if key != lead.key() or lead.observedAt > now:
            continue
        if lead.topic in ("grid", "gridDemand"):
            power.append(lead)
        elif lead.topic in REGIONS:
            incidents.append(lead)
    for grid in power:
        for incident in incidents:
            if matches_power(grid, incident):
                yield grid, incident
