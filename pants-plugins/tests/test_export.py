"""Tests of `pants export --resolve=<JVM resolve>`, run as a user runs it."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import pytest
from pants.core.goals import export as pants_export
from pants.core.goals.export import Export
from pants.core.goals.generate_lockfiles import UnrecognizedResolveNamesError
from pants.core.target_types import ResourcesGeneratorTarget, ResourceTarget
from pants.core.util_rules import distdir
from pants.engine.internals.scheduler import ExecutionError
from pants.testutil.rule_runner import PYTHON_BOOTSTRAP_ENV, GoalRuleResult, RuleRunner
from pants_backend_clojure import register
from tests.clojure_test_fixtures import local_jar_artifacts

_LOCKFILES = {"one": "locks/one.lock", "two": "locks/two.lock"}


@pytest.fixture
def rule_runner() -> RuleRunner:
    return RuleRunner(
        rules=[*register.rules(), *pants_export.rules(), *distdir.rules()],
        target_types=[*register.target_types(), ResourcesGeneratorTarget, ResourceTarget],
    )


def _export(rule_runner: RuleRunner, files: Mapping[str, str | bytes], *resolves: str) -> GoalRuleResult:
    rule_runner.write_files(files)
    return rule_runner.run_goal_rule(
        Export,
        global_args=[
            f"--jvm-resolves={_LOCKFILES!r}",
            "--jvm-default-resolve=one",
            "--source-root-patterns=['src', 'test', 'resources']",
        ],
        args=[f"--resolve={resolve}" for resolve in resolves],
        env_inherit=PYTHON_BOOTSTRAP_ENV,
    )


def _jars(resolve: str, *names: str) -> dict[str, str | bytes]:
    """`jvm_artifact` targets of `resolve` with a JAR each, a stand-in for Clojure's among them, and their lockfile."""
    return local_jar_artifacts(
        {name: [f"{name}/core.clj"] for name in ("clojure", *names)},
        coordinates={"clojure": ("org.clojure", "clojure")},
        directory=f"3rdparty/{resolve}",
        resolve=resolve,
        lockfile=_LOCKFILES[resolve],
    )


def _exported(rule_runner: RuleRunner, resolve: str) -> tuple[list[str], set[str]]:
    """The entries of an exported classpath, from the build root, and the names of the exported JARs."""
    directory = Path(rule_runner.build_root, "dist/export/jvm", resolve)
    entries = (directory / "classpath").read_text().removesuffix("\n").split(os.pathsep)
    assert all(os.path.isabs(entry) and os.path.exists(entry) for entry in entries)
    return [os.path.relpath(entry, rule_runner.build_root) for entry in entries], {jar.name for jar in (directory / "jars").iterdir()}


_CLOJURE_JAR = "org.clojure_clojure_1.0.jar"


def test_exports_the_source_roots_and_every_jar_of_the_resolve(rule_runner: RuleRunner) -> None:
    result = _export(
        rule_runner,
        {
            **_jars("one", "b", "a"),
            **_jars("two", "c"),
            "app/src/BUILD": "clojure_sources(resolve='one')\n",
            "app/src/app.clj": "(ns app)\n",
            "app/resources/BUILD": "resources(sources=['*.txt'])\n",
            "app/resources/data.txt": "",
            "app/test/BUILD": "clojure_tests(resolve='one')\n",
            "app/test/app_test.clj": "(ns app-test (:require [app]))\n",
            "other/src/BUILD": "clojure_sources(resolve='two')\n",
            "other/src/other.clj": "(ns other)\n",
        },
        "one",
    )

    assert result.exit_code == 0
    assert "Wrote classpath and 3 JARs for one to dist/export/jvm/one" in result.stdout
    entries, jars = _exported(rule_runner, "one")
    # Sources before JARs, those of tests last among them, and the JARs in the lockfile's order.
    assert entries == [
        "app/resources",
        "app/src",
        "app/test",
        f"dist/export/jvm/one/jars/{_CLOJURE_JAR}",
        "dist/export/jvm/one/jars/com.example_b_1.0.jar",
        "dist/export/jvm/one/jars/com.example_a_1.0.jar",
    ]
    assert jars == {_CLOJURE_JAR, "com.example_a_1.0.jar", "com.example_b_1.0.jar"}
    assert not Path(rule_runner.build_root, "dist/export/jvm/two").exists()


def test_exports_several_resolves_and_leaves_no_old_jars(rule_runner: RuleRunner) -> None:
    _export(rule_runner, {**_jars("one", "a", "b"), **_jars("two", "c")}, "one", "two")
    assert _exported(rule_runner, "one")[1] == {_CLOJURE_JAR, "com.example_a_1.0.jar", "com.example_b_1.0.jar"}
    assert _exported(rule_runner, "two")[1] == {_CLOJURE_JAR, "com.example_c_1.0.jar"}

    _export(rule_runner, _jars("one", "a"), "one")
    assert _exported(rule_runner, "one")[1] == {_CLOJURE_JAR, "com.example_a_1.0.jar"}


def test_a_resolve_without_a_lockfile_says_how_to_make_one(rule_runner: RuleRunner) -> None:
    with pytest.raises(ExecutionError) as raised:
        _export(rule_runner, {}, "one")

    message = str(raised.value.wrapped_exceptions[0])
    assert "`locks/one.lock` of the resolve `one` does not exist" in message
    assert "pants generate-lockfiles --resolve=one" in message


def test_an_unknown_resolve_is_left_for_pants_to_report(rule_runner: RuleRunner) -> None:
    with pytest.raises(ExecutionError) as raised:
        _export(rule_runner, _jars("one"), "three")

    assert isinstance(raised.value.wrapped_exceptions[0], UnrecognizedResolveNamesError)
