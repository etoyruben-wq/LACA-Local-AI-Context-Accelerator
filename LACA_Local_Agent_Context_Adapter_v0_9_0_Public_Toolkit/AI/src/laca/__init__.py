__version__ = "0.9.0"

from .retrieval import (
    DeterministicTestEmbeddingBackend,
    EvidenceQuery,
    EvidenceRecord,
    EvidenceResponse,
    EvidenceResult,
    LACAEvidenceIndex,
    RerankerPolicy,
)
from .evidence_graph import (
    EvidenceNode,
    EvidenceRelation,
    TypedEvidenceGraph,
)
from .project_tools import (
    AdvancedCodeAnalyzer,
    ContextOptimizer,
    MergeReport,
    ProjectGuardV2,
    SmartTaskPrioritizer,
    StateMerger,
    TaskCandidate,
    build_manifest,
    collect_project_metrics,
    generate_changelog,
)

__all__ = [
    "__version__",
    "LACAEvidenceIndex",
    "EvidenceRecord",
    "EvidenceQuery",
    "EvidenceResult",
    "EvidenceResponse",
    "DeterministicTestEmbeddingBackend",
    "RerankerPolicy",
    "EvidenceNode",
    "EvidenceRelation",
    "TypedEvidenceGraph",
    "AdvancedCodeAnalyzer",
    "collect_project_metrics",
    "SmartTaskPrioritizer",
    "TaskCandidate",
    "ContextOptimizer",
    "StateMerger",
    "MergeReport",
    "ProjectGuardV2",
    "build_manifest",
    "generate_changelog",
]
