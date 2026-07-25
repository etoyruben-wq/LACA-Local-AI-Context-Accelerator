from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

ALLOWED_NODE_TYPES = {
    "DOCUMENT",
    "RECORD",
    "CLAIM",
    "EVIDENCE",
    "SOURCE",
    "TOPIC",
    "ENTITY",
    "TASK",
    "TOOL",
    "VALIDATOR",
    "ERROR",
    "VERSION",
}

ALLOWED_RELATION_TYPES = {
    "DERIVED_FROM",
    "SUPPORTS",
    "CONTRADICTS",
    "DUPLICATE_OF",
    "SUPERSEDES",
    "RELATED_TO",
    "REQUIRES",
    "PRODUCED_BY",
    "VALIDATED_BY",
    "PART_OF",
    "REFERENCES",
}

ALLOWED_RELATION_STATES = {
    "candidate",
    "validation_pending",
    "validated",
    "weakened",
    "revalidation_required",
    "superseded",
    "cleared",
    "rejected",
    "archived",
}


@dataclass(slots=True)
class EvidenceNode:
    node_id: str
    node_type: str
    label: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class EvidenceRelation:
    relation_id: str
    relation_type: str
    source_node_id: str
    target_node_id: str
    direction: str = "directed"
    scope: dict[str, Any] = field(default_factory=dict)
    valid_from: str | None = None
    valid_until: str | None = None
    status: str = "candidate"
    provenance: dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0


class TypedEvidenceGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, EvidenceNode] = {}
        self.relations: dict[str, EvidenceRelation] = {}
        self.outgoing: dict[str, list[str]] = defaultdict(list)
        self.incoming: dict[str, list[str]] = defaultdict(list)

    def add_node(self, node: EvidenceNode) -> None:
        if node.node_type not in ALLOWED_NODE_TYPES:
            raise ValueError(f"unsupported node type: {node.node_type}")
        self.nodes[node.node_id] = node

    def add_relation(
        self,
        relation: EvidenceRelation,
        *,
        validate_candidate: bool = False,
    ) -> None:
        if relation.relation_type not in ALLOWED_RELATION_TYPES:
            raise ValueError(
                f"unsupported relation type: {relation.relation_type}"
            )
        if relation.status not in ALLOWED_RELATION_STATES:
            raise ValueError(f"unsupported relation state: {relation.status}")
        if not relation.source_node_id or not relation.target_node_id:
            raise ValueError("source and target nodes are required")
        if (
            relation.source_node_id not in self.nodes
            or relation.target_node_id not in self.nodes
        ):
            raise ValueError("both relation nodes must exist")
        if validate_candidate and relation.status == "candidate":
            relation.status = "validated"
        self.relations[relation.relation_id] = relation
        self.outgoing[relation.source_node_id].append(relation.relation_id)
        self.incoming[relation.target_node_id].append(relation.relation_id)

    def validate_relation(self, relation_id: str) -> None:
        relation = self.relations[relation_id]
        if relation.status not in {"candidate", "validation_pending"}:
            raise ValueError(
                f"cannot validate relation in state {relation.status}"
            )
        relation.status = "validated"

    def neighbors(
        self,
        node_id: str,
        relation_type: str | None = None,
        *,
        validated_only: bool = True,
    ) -> list[str]:
        output: list[str] = []
        for relation_id in self.outgoing.get(node_id, []):
            relation = self.relations[relation_id]
            if validated_only and relation.status != "validated":
                continue
            if (
                relation_type is not None
                and relation.relation_type != relation_type
            ):
                continue
            output.append(relation.target_node_id)
        return output

    def relation_score(
        self,
        source_node_id: str,
        target_node_id: str,
    ) -> float:
        score = 0.0
        for relation_id in self.outgoing.get(source_node_id, []):
            relation = self.relations[relation_id]
            if (
                relation.target_node_id == target_node_id
                and relation.status == "validated"
            ):
                score = max(
                    score,
                    max(0.0, min(1.0, relation.confidence)),
                )
        return score

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": [
                {
                    "node_id": node.node_id,
                    "node_type": node.node_type,
                    "label": node.label,
                    "metadata": node.metadata,
                }
                for node in self.nodes.values()
            ],
            "relations": [
                {
                    "relation_id": relation.relation_id,
                    "relation_type": relation.relation_type,
                    "source_node_id": relation.source_node_id,
                    "target_node_id": relation.target_node_id,
                    "direction": relation.direction,
                    "scope": relation.scope,
                    "valid_from": relation.valid_from,
                    "valid_until": relation.valid_until,
                    "status": relation.status,
                    "provenance": relation.provenance,
                    "confidence": relation.confidence,
                }
                for relation in self.relations.values()
            ],
        }
