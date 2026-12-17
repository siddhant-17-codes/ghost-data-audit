"""The queryable observation index (Phase 3a: lookup only; linking and policy come later).

Two inverted maps are enough for the later phases: identifier -> observations and resource_id ->
observations. Identifier keys are the typed strings from ``Observation.identifiers()``, so
every lookup is an exact match after the one-time normalisation (D3: no fuzzy matching).
"""
from collections import defaultdict
from pathlib import Path

from evidence import registry
from evidence.schema import Identifiers, Observation, norm_phone


def identifier_key(value: str) -> str:
    """Turn a raw query value (email / user_id / hash / phone) into the index key."""
    ids = Identifiers().add_any(value)
    if ids.emails:
        return f"email:{next(iter(ids.emails))}"
    if ids.users:
        return f"user:{next(iter(ids.users))}"
    if ids.hashes:
        return f"hash:{next(iter(ids.hashes))}"
    if (p := norm_phone(value)):
        return f"phone:{p}"
    raise ValueError(f"{value!r} is not an email, user_id, email hash or phone")


class ObservationIndex:
    def __init__(self, observations: list[Observation]):
        self.observations = observations
        self._by_identifier = defaultdict(list)
        self._by_resource = defaultdict(list)
        for o in observations:
            for key in o.identifiers():
                self._by_identifier[key].append(o)
            if o.resource_id:
                self._by_resource[o.resource_id].append(o)

    @classmethod
    def from_dataset(cls, dataset: Path, vision: bool = False):
        obs, reports, pending = registry.build(dataset, vision=vision)
        idx = cls(obs)
        idx.reports, idx.pending = reports, pending
        return idx

    def mentioning(self, *values: str) -> list[Observation]:
        """Observations that mention ANY of the values, ordered by source time then source id."""
        seen, out = set(), []
        for v in values:
            for o in self._by_identifier.get(identifier_key(v), ()):
                if id(o) not in seen:
                    seen.add(id(o))
                    out.append(o)
        return sorted(out, key=lambda o: (o.source_time or "", o.source_id, o.line_ref))

    def by_key(self, key: str) -> list[Observation]:
        """Observations holding an already-normalised typed key such as ``email:a@b.c``."""
        return self._by_identifier.get(key, [])

    def snapshot_units(self, system_id: str) -> list[dict]:
        """Full-snapshot units for one system (D6): one per (file, snapshot_time), with the resource ids
        and identifier keys that appear in it. Built once; used to prove absence."""
        if not hasattr(self, "_units"):
            units = {}
            for o in self.observations:
                if o.snapshot_time is None:
                    continue
                u = units.setdefault((o.system_id, o.source_id, o.snapshot_time),
                                     {"source_id": o.source_id, "snapshot_time": o.snapshot_time,
                                      "capture_time": o.capture_time, "resources": set(), "keys": set()})
                if o.resource_id:
                    u["resources"].add(o.resource_id)
                u["keys"] |= o.identifiers()
            self._units = {}
            for (system, _, _), u in units.items():
                self._units.setdefault(system, []).append(u)
        return self._units.get(system_id, [])

    def worker_activities(self, target_system: str, event_type: str) -> list[Observation]:
        """Deletion-worker claims about one system and event type (the raw material of the L4 link)."""
        if not hasattr(self, "_worker"):
            self._worker = defaultdict(list)
            for o in self.observations:
                if o.is_claim and o.fields.get("source_system") == "deletion_worker":
                    self._worker[(o.system_id, o.record_type)].append(o)
        return self._worker.get((target_system, event_type), [])

    def for_resource(self, resource_id: str) -> list[Observation]:
        return sorted(self._by_resource.get(resource_id, ()), key=lambda o: (o.source_time or "", o.source_id))
