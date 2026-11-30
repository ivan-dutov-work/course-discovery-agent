from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LINT = [
    sys.executable,
    "-c",
    "from importlinter.cli import lint_imports_command; lint_imports_command()",
    ".importlinter",
]

LAYERS = "Layers point one way"
STANDALONE = "pii_redaction stays standalone"
DRIVER = "SQL drivers stay at the edge"
CONNECTIONS = "Only repositories and edges open connections"
LLM = "One LLM factory"
CALLERS = "Only reasoning code calls a model"
NETWORK = "Network clients stay behind ports"


def _lint(workdir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        LINT,
        cwd=workdir,
        capture_output=True,
        text=True,
        env={"COLUMNS": "400", "PATH": ""},
        timeout=120,
    )


class ArchitectureRules(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for package in ("course_discovery", "pii_redaction"):
            shutil.copytree(ROOT / package, self.work / package, ignore=ignore)
        shutil.copy(ROOT / ".importlinter", self.work / ".importlinter")

    def _append(self, relative: str, line: str) -> None:
        with (self.work / relative).open("a", encoding="utf-8") as handle:
            handle.write("\n" + line + "\n")

    def _expect_broken(self, contract: str, needle: str) -> None:
        result = _lint(self.work)
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn(f"{contract} BROKEN", output)
        self.assertIn(needle, output)

    def test_current_tree_passes(self) -> None:
        result = _lint(self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_domain_cannot_import_upward(self) -> None:
        self._append("course_discovery/domain/models.py", "import course_discovery.effects.models")
        self._expect_broken(LAYERS, "course_discovery.domain.models -> course_discovery.effects.models")

    def test_domain_cannot_import_a_sibling_layer(self) -> None:
        self._append("course_discovery/domain/models.py", "import course_discovery.guardrails")
        self._expect_broken(LAYERS, "course_discovery.domain.models -> course_discovery.guardrails")

    def test_features_stay_independent(self) -> None:
        self._append(
            "course_discovery/research_agent/planning/nodes.py",
            "import course_discovery.review.router",
        )
        self._expect_broken(LAYERS, "course_discovery.research_agent.planning.nodes -> course_discovery.review.router")

    def test_review_cannot_import_research_agent(self) -> None:
        self._append(
            "course_discovery/review/router.py",
            "import course_discovery.research_agent.cache.dedup",
        )
        self._expect_broken(LAYERS, "course_discovery.review.router -> course_discovery.research_agent.cache.dedup")

    def test_new_import_of_app_from_a_feature_is_rejected(self) -> None:
        self._append(
            "course_discovery/research_agent/validation/nodes.py",
            "import course_discovery.app.cli",
        )
        self._expect_broken(LAYERS, "course_discovery.research_agent.validation.nodes -> course_discovery.app.cli")

    def test_lazy_import_inside_a_function_is_seen(self) -> None:
        self._append(
            "course_discovery/guardrails/pii.py",
            "def _sneaky():\n    import course_discovery.workflows.outer_graph",
        )
        self._expect_broken(LAYERS, "course_discovery.guardrails.pii -> course_discovery.workflows.outer_graph")

    def test_from_import_form_is_seen(self) -> None:
        self._append(
            "course_discovery/persistence/postgres.py",
            "from course_discovery.research_agent.cache import repository",
        )
        self._expect_broken(LAYERS, "course_discovery.persistence.postgres -> course_discovery.research_agent")

    def test_observability_cannot_import_a_feature(self) -> None:
        self._append(
            "course_discovery/observability/tracing.py",
            "import course_discovery.memory_curator.graph",
        )
        self._expect_broken(LAYERS, "course_discovery.observability.tracing -> course_discovery.memory_curator.graph")

    def test_pii_redaction_cannot_import_the_application(self) -> None:
        self._append("pii_redaction/__init__.py", "import course_discovery.domain.state")
        self._expect_broken(STANDALONE, "pii_redaction")

    def test_feature_cannot_import_the_sql_driver(self) -> None:
        self._append("course_discovery/review/router.py", "import psycopg")
        self._expect_broken(DRIVER, "course_discovery.review.router -> psycopg")

    def test_workflows_cannot_import_the_sql_driver(self) -> None:
        self._append("course_discovery/workflows/outer_graph.py", "from psycopg import sql")
        self._expect_broken(DRIVER, "course_discovery.workflows.outer_graph -> psycopg")

    def test_domain_cannot_import_the_sql_driver(self) -> None:
        self._append("course_discovery/domain/state.py", "import psycopg.rows")
        self._expect_broken(DRIVER, "course_discovery.domain.state -> psycopg")

    def test_unlisted_package_is_rejected(self) -> None:
        package = self.work / "course_discovery" / "shared"
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        result = _lint(self.work)
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("course_discovery.shared", output)

    def test_setup_cfg_cannot_replace_the_config(self) -> None:
        (self.work / "setup.cfg").write_text(
            "[importlinter]\nroot_package = pii_redaction\n"
            "[importlinter:contract:x]\nname = Layers point one way\n"
            "type = forbidden\nsource_modules = pii_redaction\nforbidden_modules = nothing_at_all\n",
            encoding="utf-8",
        )
        self._append("course_discovery/domain/models.py", "import course_discovery.app.cli")
        self._expect_broken(LAYERS, "course_discovery.domain.models -> course_discovery.app.cli")

    def test_observability_cannot_import_the_sql_driver(self) -> None:
        self._append("course_discovery/observability/logging.py", "import psycopg")
        self._expect_broken(DRIVER, "course_discovery.observability.logging -> psycopg")

    def test_other_sql_clients_are_rejected(self) -> None:
        self._append("course_discovery/review/router.py", "import sqlalchemy")
        self._expect_broken(DRIVER, "course_discovery.review.router -> sqlalchemy")

    def test_driver_cannot_be_laundered_through_a_helper(self) -> None:
        (self.work / "course_discovery" / "domain" / "dbutil.py").write_text(
            "import psycopg\n", encoding="utf-8"
        )
        self._append("course_discovery/domain/state.py", "import course_discovery.domain.dbutil")
        self._expect_broken(DRIVER, "course_discovery.domain.dbutil -> psycopg")

    def test_llm_factory_cannot_import_upward(self) -> None:
        self._append("course_discovery/llm.py", "import course_discovery.review.router")
        self._expect_broken(LAYERS, "course_discovery.llm -> course_discovery.review.router")

    def test_domain_cannot_import_the_llm_factory(self) -> None:
        self._append("course_discovery/domain/models.py", "import course_discovery.llm")
        self._expect_broken(LAYERS, "course_discovery.domain.models -> course_discovery.llm")

    def test_persistence_cannot_call_a_model(self) -> None:
        self._append("course_discovery/persistence/postgres.py", "import course_discovery.llm")
        self._expect_broken(CALLERS, "course_discovery.persistence.postgres -> course_discovery.llm")

    def test_effects_cannot_call_a_model(self) -> None:
        self._append("course_discovery/effects/worker.py", "from course_discovery.llm import build_llm")
        self._expect_broken(CALLERS, "course_discovery.effects.worker -> course_discovery.llm")

    def test_privacy_cannot_call_a_model(self) -> None:
        self._append("course_discovery/privacy/registry.py", "import course_discovery.llm")
        self._expect_broken(CALLERS, "course_discovery.privacy.registry -> course_discovery.llm")

    def test_feature_cannot_open_a_connection(self) -> None:
        self._append(
            "course_discovery/research_agent/planning/nodes.py",
            "from course_discovery.persistence.postgres import connect",
        )
        self._expect_broken(CONNECTIONS, "course_discovery.research_agent.planning.nodes -> course_discovery.persistence.postgres")

    def test_second_llm_client_is_rejected(self) -> None:
        self._append("course_discovery/review/router.py", "import langchain_openai")
        self._expect_broken(LLM, "course_discovery.review.router -> langchain_openai")

    def test_feature_cannot_call_the_network_directly(self) -> None:
        self._append("course_discovery/review/router.py", "import httpx")
        self._expect_broken(NETWORK, "course_discovery.review.router -> httpx")

    def test_fixing_an_ignored_violation_requires_dropping_the_ignore(self) -> None:
        path = self.work / "course_discovery/workflows/outer_graph.py"
        source = path.read_text(encoding="utf-8")
        marker = "from course_discovery.app.gateway import gateway_node\n"
        self.assertIn(marker, source)
        path.write_text(source.replace(marker, "gateway_node = None\n"), encoding="utf-8")
        result = _lint(self.work)
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("course_discovery.workflows.outer_graph -> course_discovery.app.gateway", output)


if __name__ == "__main__":
    unittest.main()
