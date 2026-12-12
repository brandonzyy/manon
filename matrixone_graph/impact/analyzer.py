"""Impact analyzer - main orchestrator using CodeGraph traversal."""
from __future__ import annotations

from pathlib import Path

from ..source_paths import is_test_file
from ..store import CodeGraph, Entity

from .models import ChangedSymbol, ChangedFile, Caller, ImpactResult
from .parsing import GitDiffParser, ChangedSymbolExtractor
from .risk_assessor import RiskAssessor


class ImpactAnalyzer:
    """Analyze impact of code changes using the knowledge graph.

    Key difference from loomgraph: finds callers via CodeGraph predecessor
    traversal instead of LightRAG NL queries. Zero LLM calls, instant results.
    """

    def __init__(self, graph: CodeGraph, repo_path: Path, max_depth: int = 2) -> None:
        self.graph = graph
        self.repo_path = repo_path
        self.max_depth = max_depth
        self._diff = GitDiffParser(repo_path)
        self._extractor = ChangedSymbolExtractor(self._diff)
        self._risk = RiskAssessor()

    def analyze_commit(self, commit: str = "HEAD") -> ImpactResult:
        label = self._diff.current_commit() if commit == "HEAD" else commit[:7]
        return self._analyze(label, *self._diff.commit_range(commit))

    def analyze_branch(self, base: str) -> ImpactResult:
        """Analyze ``base...HEAD`` — everything HEAD adds since its merge-base with ``base``."""
        return self._analyze(f"{base}...HEAD", *self._diff.branch_range(base))

    def _analyze(self, label: str, old_rev: str, new_rev: str) -> ImpactResult:
        files = self._diff.diff(old_rev, new_rev)
        return self._build_result(label, self._extractor.extract(files, old_rev, new_rev), files)

    def _build_result(
        self, commit: str, symbols: list[ChangedSymbol], files: list[ChangedFile],
    ) -> ImpactResult:
        direct, indirect, chains, boundary_count = self._find_callers(symbols)

        # Supplement with lazy import callers (function-body imports)
        seen = {f"{c.file}:{c.name}" for c in direct + indirect}
        lazy_callers = self._find_lazy_import_callers(symbols, seen)
        direct.extend(lazy_callers)

        modules = self._affected_modules(symbols, direct, indirect)
        tests = [c.file for c in direct + indirect if is_test_file(c.file)]
        result = ImpactResult(
            commit=commit, changed_symbols=symbols,
            changed_files=files,
            direct_callers=direct, indirect_callers=indirect,
            affected_modules=sorted(set(modules)),
            affected_tests=sorted(set(tests)),
            propagation_chains=chains,
            boundary_callers_count=boundary_count,
        )
        result.risk = self._risk.assess(result)
        return result

    def _callers_via(self, eid: str, kind: str) -> list[Entity]:
        """Entities with a ``kind`` edge pointing at ``eid`` (one hop, incoming only), sorted by id
        so the report and the truncated chain list are reproducible across runs."""
        return sorted(
            (ent for ent, rels in self.graph.neighbors(eid, depth=1, direction="callers")
             if any(r.kind == kind and r.tgt_id == eid for r in rels)),
            key=lambda ent: ent.id,
        )

    def _find_callers(
        self, symbols: list[ChangedSymbol],
    ) -> tuple[list[Caller], list[Caller], list[str], int]:
        """Breadth-first walk over incoming CALLS edges, up to ``max_depth`` hops.

        Changed symbols resolve to graph entities by name *and* file, so same-named
        symbols elsewhere (``main``, ``__init__`` …) do not contribute callers.
        Every changed entity is walked one level at a time in lockstep, so each caller
        is listed once at its shallowest depth from any changed symbol.
        Returns (direct, indirect, chains, boundary_count); chains run changed symbol → … → caller.
        """
        direct: list[Caller] = []
        indirect: list[Caller] = []
        chains: list[str] = []
        seen: set[str] = set()
        boundary_count = 0

        # One walk per changed entity: (visited ids, frontier of (entity id, chain so far)).
        walks: list[tuple[set[str], list[tuple[str, list[str]]]]] = [
            ({eid}, [(eid, [sym.name])])
            for sym in symbols
            for eid in self.graph.find_entity_ids(sym.name, sym.file)
        ]
        for depth in range(1, self.max_depth + 1):
            for visited, frontier in walks:
                next_frontier: list[tuple[str, list[str]]] = []
                for nid, path in frontier:
                    for ent in self._callers_via(nid, "calls"):
                        if ent.id in visited:
                            continue
                        visited.add(ent.id)
                        chain = path + [ent.name]
                        next_frontier.append((ent.id, chain))
                        key = f"{ent.file_path}:{ent.name}"
                        if key in seen:
                            continue
                        seen.add(key)
                        caller = Caller(name=ent.name, file=ent.file_path,
                                        line=ent.line_start, depth=depth)
                        if depth == 1:
                            direct.append(caller)
                            continue
                        indirect.append(caller)
                        chains.append(" → ".join(chain))
                        if depth == self.max_depth:
                            boundary_count += 1
                frontier[:] = next_frontier

        return direct, indirect, chains[:10], boundary_count

    def _find_lazy_import_callers(
        self, symbols: list[ChangedSymbol], seen: set[str],
    ) -> list[Caller]:
        """Find importers of the changed symbols (incoming IMPORTS edges).

        These represent dynamic imports that may not show up in static call graphs.
        """
        lazy: list[Caller] = []
        for sym in symbols:
            for eid in self.graph.find_entity_ids(sym.name, sym.file):
                for ent in self._callers_via(eid, "imports"):
                    key = f"{ent.file_path}:{ent.name}"
                    if key in seen:
                        continue
                    seen.add(key)
                    lazy.append(Caller(name=ent.name, file=ent.file_path,
                                       line=ent.line_start, depth=1))
        return lazy

    def _affected_modules(
        self, symbols: list[ChangedSymbol],
        direct: list[Caller], indirect: list[Caller],
    ) -> list[str]:
        modules: set[str] = set()
        for s in symbols:
            m = self._file_to_module(s.file)
            if m:
                modules.add(m)
        for c in direct + indirect:
            m = self._file_to_module(c.file)
            if m:
                modules.add(m)
        return sorted(modules)

    @staticmethod
    def _file_to_module(fp: str) -> str:
        if not fp.endswith(".py"):
            return ""
        return fp[:-3].replace("/", ".").replace("\\", ".").lstrip(".")
