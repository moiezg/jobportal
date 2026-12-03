"""Posting terms <-> the concrete skills that evidence them.

Postings often ask for a generic capability ("event streaming", "caching", "infrastructure as code")
while a resume names the tool ("Kafka", "Redis", "Terraform"). Exact keyword matching misses that, so the
local engine and the ATS check use this map:
  * a bullet naming a mapped tool counts as evidence for the posting's generic term;
  * the ATS check lists the generic term under "you have but it isn't shown";
  * the local engine may add "<posting term> (<your tool>)" to a skills line, never the bare term.
"""
from __future__ import annotations

import re

from .scoring import skills_in

# generic posting term -> (regex that finds it in a posting, concrete skills (display names) or regexes that evidence it)
GENERIC = {
    "Event streaming": (r"event[- ]streaming|streaming platforms?|event[- ]driven|pub[/ -]?sub",
                        ["Kafka", "Pulsar", "Kinesis", "Event-driven", "Pub/Sub", r"\bsns\b"]),
    "Message queues": (r"message (queues?|brokers?|bus)|queu(e|ing) systems?|asynchronous messaging",
                       ["RabbitMQ", "SQS", "Kafka", "Pub/Sub"]),
    "Observability": (r"observability|monitoring|alerting|tracing",
                      ["Datadog", "Prometheus", "Grafana", "OpenTelemetry", "New Relic", "Observability"]),
    "Infrastructure as Code": (r"infrastructure[- ]as[- ]code|\biac\b", ["Terraform", "Helm", "Ansible"]),
    "Container orchestration": (r"container orchestration|orchestration platforms?", ["Kubernetes"]),
    "Containers": (r"containeri[sz](ation|ed)|\bcontainers\b", ["Docker", "Kubernetes"]),
    "CI/CD": (r"ci/cd|continuous (integration|delivery|deployment)|build pipelines?",
              ["CI/CD", "GitLab", "Jenkins", "GitHub Actions", "ArgoCD"]),
    "Relational databases": (r"relational databases?|\brdbms\b|sql databases?",
                             ["PostgreSQL", "MySQL", "Oracle", "SQL Server"]),
    "NoSQL": (r"\bnosql\b", ["MongoDB", "DynamoDB", "Cassandra", "Redis", "Elasticsearch"]),
    "Caching": (r"\bcach(e|es|ing)\b|in-memory (stores?|data)", ["Redis"]),
    "RPC": (r"\brpc\b|remote procedure", ["gRPC"]),
    "Cloud platforms": (r"cloud (platforms?|infrastructure|services|providers?)|public cloud|cloud-native",
                        ["AWS", "GCP", "Azure"]),
    "Distributed transactions": (r"distributed transactions?|transactional consistency|eventual consistency",
                                 [r"\bsaga\b", r"two-phase commit", r"\b2pc\b"]),
    "Payments": (r"payments?\b|ledgers?\b|settlements?\b|money movement",
                 ["Payments", r"\bledgers?\b", r"\bsettlements?\b"]),
}
_COMPILED = {g: (re.compile(rx, re.I), concrete) for g, (rx, concrete) in GENERIC.items()}


def generic_terms_in(text: str) -> list[str]:
    """Generic capabilities a posting asks for, in map order."""
    return [g for g, (rx, _) in _COMPILED.items() if rx.search(text or "")]


def evidence(generic: str, text: str) -> list[str]:
    """Concrete skills in `text` that evidence `generic` (display names as written in the map)."""
    if generic not in _COMPILED:
        return []
    have = set(skills_in(text or ""))
    found = []
    for c in _COMPILED[generic][1]:
        if c.startswith("\\") or c.startswith("("):
            if re.search(c, text or "", re.I):
                found.append(re.sub(r"\\b|\?|\[.*?\]", "", c).strip())
        elif c in have:
            found.append(c)
    return found


def literal(generic: str, text: str) -> bool:
    """Does the text already use the posting's own wording for this capability?"""
    return generic in _COMPILED and _COMPILED[generic][0].search(text or "") is not None


def maps_to(generic: str, skill: str) -> bool:
    """Is `skill` one of the concrete skills that evidence `generic`? (case-insensitive, display names)"""
    if generic not in GENERIC:
        return False
    s = skill.strip().lower()
    return any(c.lower() == s for c in GENERIC[generic][1] if not c.startswith("\\"))


def labelled(generic: str, skill: str) -> str:
    """The only form a generic term may enter a skills line in: 'Caching (Redis)'."""
    return f"{generic} ({skill})"


_LABEL = re.compile(r"^(?P<generic>[^()]+?)\s*\((?P<skill>[^()]+)\)$")


def split_label(item: str) -> tuple[str, str] | None:
    """'Caching (Redis)' -> ('Caching', 'Redis') when that pairing is in the map, else None."""
    m = _LABEL.match((item or "").strip())
    if not m:
        return None
    g, s = m.group("generic").strip(), m.group("skill").strip()
    return (g, s) if maps_to(g, s) else None
