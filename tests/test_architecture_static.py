from __future__ import annotations

import ast
import configparser
import re
import sys
import tomllib
import unittest
from pathlib import Path

import grimp

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("course_discovery", "pii_redaction")

EXPECTED_CONTRACTS = {
    "Layers point one way",
    "pii_redaction stays standalone",
    "SQL drivers stay at the edge",
    "Only repositories and edges open connections",
    "One LLM factory",
    "Network clients stay behind ports",
}

EXPECTED_LAYERS = (
    "app | chat",
    "workflows",
    "research_agent | review | memory_curator | conversation | jobs",
    "effects | privacy",
    "persistence",
    "resilience",
    "guardrails",
    "observability",
    "domain",
)

EXPECTED_IGNORES = {
    "Layers point one way": {
        "course_discovery.review.router -> course_discovery.app.llm",
        "course_discovery.review.router -> course_discovery.app.prompts",
        "course_discovery.research_agent.synthesis.nodes -> course_discovery.app.llm",
        "course_discovery.research_agent.synthesis.nodes -> course_discovery.app.prompts",
        "course_discovery.research_agent.tagging.tagger -> course_discovery.app.prompts",
        "course_discovery.memory_curator.graph -> course_discovery.app.llm",
        "course_discovery.memory_curator.graph -> course_discovery.app.prompts",
        "course_discovery.workflows.outer_graph -> course_discovery.app.gateway",
        "course_discovery.memory_curator.graph -> course_discovery.review.router",
        "course_discovery.memory_curator.graph -> course_discovery.research_agent.memory.repository",
        "course_discovery.effects.__main__ -> course_discovery.research_agent.cache.repository",
        "course_discovery.observability.metrics -> course_discovery.effects.models",
        "course_discovery.observability.logging -> course_discovery.guardrails",
        "course_discovery.persistence.checkpointer -> course_discovery.privacy.registry",
        "course_discovery.chat.runner -> course_discovery.app.cli",
        "course_discovery.jobs.tagging -> course_discovery.research_agent.tagging.vocabulary",
        "course_discovery.jobs.tagging_graph -> course_discovery.research_agent.tagging.vocabulary",
        "course_discovery.effects.handlers -> course_discovery.jobs.tagging",
    },
    "SQL drivers stay at the edge": {
        "course_discovery.persistence.** -> psycopg",
        "course_discovery.effects.postgres_store -> psycopg",
        "course_discovery.privacy.sources -> psycopg",
        "course_discovery.resilience -> psycopg",
        "course_discovery.research_agent.memory.repository -> psycopg",
        "course_discovery.chat.store -> psycopg",
    },
    "Only repositories and edges open connections": {
        "course_discovery.research_agent.*.repository -> course_discovery.persistence.postgres",
        "course_discovery.research_agent.embeddings.__main__ -> course_discovery.persistence.postgres",
        "course_discovery.jobs.tagging -> course_discovery.persistence.postgres",
        "course_discovery.jobs.tagging_graph -> course_discovery.persistence.postgres",
        "course_discovery.jobs.__main__ -> course_discovery.effects.postgres_store",
    },
    "One LLM factory": {
        "course_discovery.app.llm -> langchain_openrouter",
        "course_discovery.research_agent.synthesis.nodes -> langchain_openrouter",
    },
    "Network clients stay behind ports": {
        "course_discovery.research_agent.embeddings.openrouter -> httpx",
        "course_discovery.conversation.selector -> httpx",
    },
}

CHAT_MODEL_CLASS = re.compile(
    r"Chat(OpenRouter|OpenAI|Anthropic|Google|Mistral|Ollama|Bedrock|Groq|Cohere|Fireworks|Together|DeepSeek|Vertex|Azure)"
)
DYNAMIC_IMPORT_ALLOWED = {"course_discovery/app/cli.py"}
LLM_CONSTRUCTION_ALLOWED = {"course_discovery/app/llm.py"}
THIRD_PARTY_ALLOWED = {
    "cryptography",
    "dotenv",
    "httpx",
    "langchain_core",
    "langchain_openrouter",
    "langgraph",
    "openinference",
    "opentelemetry",
    "presidio_analyzer",
    "presidio_anonymizer",
    "psycopg",
    "pydantic",
    "rapidfuzz",
}


def _read_config() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(delimiters=("=",), interpolation=None)
    parser.optionxform = str
    parser.read(ROOT / ".importlinter", encoding="utf-8")
    return parser


def _lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


def _python_files() -> list[Path]:
    files: list[Path] = []
    for package in PACKAGES:
        files.extend((ROOT / package).rglob("*.py"))
    return sorted(files)


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


class ConfigIsTamperEvident(unittest.TestCase):
    def setUp(self) -> None:
        self.config = _read_config()
        self.contracts = {
            self.config[section]["name"]: self.config[section]
            for section in self.config.sections()
            if section.startswith("importlinter:contract:")
        }

    def test_the_contract_set_is_exactly_the_expected_one(self) -> None:
        self.assertEqual(set(self.contracts), EXPECTED_CONTRACTS)

    def test_layers_are_exactly_the_expected_ones(self) -> None:
        layers = self.contracts["Layers point one way"]
        self.assertEqual(tuple(_lines(layers["layers"])), EXPECTED_LAYERS)
        self.assertEqual(_lines(layers["containers"]), ["course_discovery"])
        self.assertEqual(layers["exhaustive"].lower(), "true")

    def test_ignore_lists_only_shrink_through_this_file(self) -> None:
        for name, expected in EXPECTED_IGNORES.items():
            actual = set(_lines(self.contracts[name].get("ignore_imports", "")))
            self.assertEqual(actual, expected, name)
        self.assertNotIn("ignore_imports", self.contracts["pii_redaction stays standalone"])

    def test_layer_ignores_have_no_wildcards(self) -> None:
        for entry in _lines(self.contracts["Layers point one way"]["ignore_imports"]):
            self.assertNotIn("*", entry)

    def test_unmatched_ignores_are_errors(self) -> None:
        for name, contract in self.contracts.items():
            if "ignore_imports" in contract:
                self.assertEqual(contract["unmatched_ignore_imports_alerting"], "error", name)

    def test_no_other_config_source_competes(self) -> None:
        setup_cfg = ROOT / "setup.cfg"
        if setup_cfg.exists():
            self.assertNotIn("[importlinter", setup_cfg.read_text(encoding="utf-8"))
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertNotIn("importlinter", pyproject.get("tool", {}))

    def test_ci_passes_the_config_explicitly(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("lint-imports .importlinter", workflow)


class SourceRulesThatImportsCannotSee(unittest.TestCase):
    def test_no_string_based_imports(self) -> None:
        offenders = []
        for path in _python_files():
            if _relative(path) in DYNAMIC_IMPORT_ALLOWED:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in {"import_module", "__import__"}:
                    offenders.append(f"{_relative(path)}:{node.lineno}")
        self.assertEqual(offenders, [])

    def test_chat_models_are_built_only_by_the_factory(self) -> None:
        offenders = []
        for path in _python_files():
            if _relative(path) in LLM_CONSTRUCTION_ALLOWED:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name == "init_chat_model" or CHAT_MODEL_CLASS.match(name):
                    offenders.append(f"{_relative(path)}:{node.lineno} {name}")
        self.assertEqual(offenders, [])

    def test_postgres_saver_stays_in_persistence(self) -> None:
        offenders = []
        for path in _python_files():
            if _relative(path).startswith("course_discovery/persistence/"):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                modules: list[str] = []
                if isinstance(node, ast.ImportFrom) and node.module:
                    modules = [node.module]
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                for module in modules:
                    if module.startswith("langgraph.checkpoint.postgres"):
                        offenders.append(f"{_relative(path)}:{node.lineno}")
        self.assertEqual(offenders, [])

    def test_package_init_has_no_imports(self) -> None:
        tree = ast.parse((ROOT / "course_discovery/__init__.py").read_text(encoding="utf-8"))
        self.assertEqual(
            [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))],
            [],
        )

    def test_third_party_imports_are_an_allowlist(self) -> None:
        graph = grimp.build_graph(*PACKAGES, include_external_packages=True)
        seen = {module.split(".")[0] for module in graph.modules}
        unexpected = seen - set(PACKAGES) - set(sys.stdlib_module_names) - THIRD_PARTY_ALLOWED
        self.assertEqual(sorted(unexpected), [])


if __name__ == "__main__":
    unittest.main()
