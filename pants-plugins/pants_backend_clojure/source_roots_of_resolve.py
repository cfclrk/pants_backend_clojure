"""The source roots of a resolve's Clojure code, for tools outside Pants that load it."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePath

from pants.core.target_types import ResourceSourceField
from pants.engine.internals.graph import transitive_targets
from pants.engine.rules import collect_rules, concurrently, implicitly, rule
from pants.engine.target import AllTargets, Target, TransitiveTargetsRequest
from pants.jvm.subsystems import JvmSubsystem
from pants.jvm.target_types import JvmResolveField
from pants.source.source_root import SourceRootsRequest, get_source_roots

from pants_backend_clojure.target_types import ClojureSourceField, ClojureTestSourceField


@dataclass(frozen=True)
class SourceRootsOfResolveRequest:
    resolve: str


@dataclass(frozen=True)
class SourceRootsOfResolve:
    """Source roots, from the build root, sorted."""

    paths: tuple[str, ...]
    # Those that only tests, and the resources that only tests depend on, are under.
    test_paths: tuple[str, ...]


def in_resolve(target: Target, jvm: JvmSubsystem, resolve: str) -> bool:
    return target.has_field(JvmResolveField) and target[JvmResolveField].normalized_value(jvm) == resolve


def _resource_files(targets: Iterable[Target]) -> set[str]:
    return {target[ResourceSourceField].file_path for target in targets if target.has_field(ResourceSourceField)}


@rule
async def source_roots_of_resolve(request: SourceRootsOfResolveRequest, all_targets: AllTargets, jvm: JvmSubsystem) -> SourceRootsOfResolve:
    sources = [target for target in all_targets if target.has_field(ClojureSourceField) and in_resolve(target, jvm, request.resolve)]
    # The source field of a test is a kind of `ClojureSourceField`.
    tests = [target for target in sources if target.has_field(ClojureTestSourceField)]
    sources = [target for target in sources if not target.has_field(ClojureTestSourceField)]

    # The resources that the code depends on are on its classpath in Pants, and so their source
    # roots are paths here: `(io/resource "config.edn")` is to find the file in an editor's REPL
    # as it does in `pants repl`. Which resources those are is a matter of dependencies, declared
    # and inferred, since a `resources` target has no resolve of its own.
    of_sources, of_tests = await concurrently(
        transitive_targets(TransitiveTargetsRequest([target.address for target in sources]), **implicitly()),
        transitive_targets(TransitiveTargetsRequest([target.address for target in tests]), **implicitly()),
    )
    source_files = {target[ClojureSourceField].file_path for target in sources} | _resource_files(of_sources.closure)
    test_files = ({target[ClojureSourceField].file_path for target in tests} | _resource_files(of_tests.closure)) - source_files

    # The paths are Pants' source roots, those of `[source]` in pants.toml: the directories that
    # `test`, `check`, `package` and the REPL look namespaces up from.
    roots = await get_source_roots(SourceRootsRequest.for_files([*source_files, *test_files]))
    paths = {roots.path_to_root[PurePath(file)].path for file in source_files}
    test_paths = {roots.path_to_root[PurePath(file)].path for file in test_files} - paths
    return SourceRootsOfResolve(tuple(sorted(paths)), tuple(sorted(test_paths)))


def rules():
    return collect_rules()
