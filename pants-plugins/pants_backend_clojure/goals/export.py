"""`pants export --resolve=<JVM resolve>`: the JARs of a resolve and a classpath, for editors.

Pants exports Python resolves as virtualenvs, and leaves JVM resolves to backends.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from pants.base.build_root import BuildRoot
from pants.core.goals.export import ExportError, ExportRequest, ExportResult, ExportResults, ExportSubsystem
from pants.core.util_rules.distdir import DistDir
from pants.engine.fs import EMPTY_DIGEST, AddPrefix, CreateDigest, FileContent, MergeDigests, PathGlobs
from pants.engine.intrinsics import add_prefix, create_digest, merge_digests, path_globs_to_digest
from pants.engine.rules import collect_rules, concurrently, implicitly, rule
from pants.engine.unions import UnionRule
from pants.jvm.resolve.coursier_fetch import coursier_fetch_lockfile, get_coursier_lockfile_for_resolve
from pants.jvm.resolve.key import CoursierResolveKey
from pants.jvm.subsystems import JvmSubsystem
from pants.util.strutil import path_safe, pluralize

from pants_backend_clojure import source_roots_of_resolve
from pants_backend_clojure.source_roots_of_resolve import SourceRootsOfResolveRequest
from pants_backend_clojure.source_roots_of_resolve import source_roots_of_resolve as get_source_roots_of_resolve

_JARS = "jars"
_CLASSPATH = "classpath"


@dataclass(frozen=True)
class ExportJvmResolvesRequest(ExportRequest):
    pass


@dataclass(frozen=True)
class ExportJvmResolveRequest:
    resolve: str


@rule
async def export_jvm_resolve(request: ExportJvmResolveRequest, jvm: JvmSubsystem, build_root: BuildRoot, dist_dir: DistDir) -> ExportResult:
    resolve = request.resolve
    lockfile_path = jvm.resolves[resolve]
    lockfile_digest = await path_globs_to_digest(PathGlobs([lockfile_path]))
    if lockfile_digest == EMPTY_DIGEST:
        raise ExportError(
            f"The lockfile `{lockfile_path}` of the resolve `{resolve}` does not exist. "
            f"Run `pants generate-lockfiles --resolve={resolve}` to generate it."
        )
    lockfile = await get_coursier_lockfile_for_resolve(CoursierResolveKey(resolve, lockfile_path, lockfile_digest))
    jars, roots = await concurrently(
        coursier_fetch_lockfile(lockfile),
        get_source_roots_of_resolve(SourceRootsOfResolveRequest(resolve), **implicitly()),
    )

    reldir = os.path.join("jvm", path_safe(resolve))
    # Absolute, so that the classpath works from any directory.
    jars_directory = os.path.join(build_root.path, dist_dir.relpath, "export", reldir, _JARS)
    classpath = [
        *(os.path.normpath(os.path.join(build_root.path, path)) for path in (*roots.paths, *roots.test_paths)),
        *(os.path.join(jars_directory, name) for jar in jars for name in jar.filenames),
    ]
    all_jars = await merge_digests(MergeDigests(jar.digest for jar in jars))
    jars_digest, classpath_digest = await concurrently(
        add_prefix(AddPrefix(all_jars, _JARS)),
        create_digest(CreateDigest([FileContent(_CLASSPATH, f"{os.pathsep.join(classpath)}\n".encode())])),
    )
    return ExportResult(
        f"classpath and {pluralize(len(lockfile.entries), 'JAR')} for {resolve}",
        reldir,
        digest=await merge_digests(MergeDigests([jars_digest, classpath_digest])),
        resolve=resolve,
    )


@rule
async def export_jvm_resolves(_: ExportJvmResolvesRequest, export_subsystem: ExportSubsystem, jvm: JvmSubsystem) -> ExportResults:
    # `--resolve` also names resolves of other backends, which export those themselves.
    return ExportResults(
        await concurrently(
            export_jvm_resolve(ExportJvmResolveRequest(resolve), **implicitly())
            for resolve in dict.fromkeys(export_subsystem.resolve)
            if resolve in jvm.resolves
        )
    )


def rules():
    return [
        *collect_rules(),
        *source_roots_of_resolve.rules(),
        UnionRule(ExportRequest, ExportJvmResolvesRequest),
    ]
