from __future__ import annotations

import os
import unittest
import uuid
from unittest.mock import patch

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from course_discovery.workflows.initial_state import initial_state
from course_discovery.domain.models import DeliveryStatus
from course_discovery.effects.factory import set_gateway
from course_discovery.persistence.checkpointer import build_serde, memory_saver
from course_discovery.research_agent.cache import nodes as cache_nodes
from course_discovery.resilience import RETRY_SETTINGS
from course_discovery.workflows import research_graph as research_module
from course_discovery.workflows.outer_graph import build_graph

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
USER_ID = "cli-user"


QUERY = "Find free Python courses with certificate for beginners"
FAST_RETRY = {**RETRY_SETTINGS, "initial_interval": 0.0, "jitter": False}
STATE_KEYS = ("valid_courses", "digest", "routing_decision")


def _count(conn, sql: str) -> int:
    return conn.execute(sql).fetchone()[0]


def _view(values: dict) -> dict:
    return {key: values.get(key) for key in STATE_KEYS}


def _durable_saver():
    return AsyncPostgresSaver.from_conn_string(TEST_DATABASE_URL, serde=build_serde())


def _thread(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}}


async def _subgraph_snapshot(graph, saver, thread_id: str, next_node: str):
    namespaces = set()
    async for saved in saver.alist(_thread(thread_id)):
        namespace = saved.config["configurable"].get("checkpoint_ns", "")
        if namespace:
            namespaces.add(namespace)
    assert len(namespaces) == 1, namespaces
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": namespaces.pop()}}
    async for snapshot in graph.aget_state_history(config):
        if snapshot.next == (next_node,):
            return snapshot
    raise AssertionError(f"no subgraph checkpoint before {next_node}")


class _StageCalls:
    def __init__(self):
        self.count = 0
        real = cache_nodes.stage_courses

        def counting(*args, **kwargs):
            self.count += 1
            return real(*args, **kwargs)

        self.patcher = patch.object(cache_nodes, "stage_courses", counting)

    def __enter__(self):
        self.patcher.start()
        return self

    def __exit__(self, *exc):
        self.patcher.stop()


@unittest.skipUnless(TEST_DATABASE_URL, "TEST_DATABASE_URL not set")
class PostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"DATABASE_URL": TEST_DATABASE_URL})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("OPENROUTER_API_KEY", None)
        set_gateway(None)
        self.addCleanup(set_gateway, None)

        self.conn = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "TRUNCATE recommendation_events, course_evidence, courses, pending_courses, users CASCADE"
        )
        self.conn.execute("INSERT INTO users (id) VALUES (%s)", (USER_ID,))

    async def _run_to_publish(self, run_id: str):
        graph = build_graph()
        config: RunnableConfig = {"configurable": {"thread_id": run_id}}
        query = "Find free Python courses with certificate for beginners"
        await graph.ainvoke(initial_state(query, "cli-user"), config)
        graph.update_state(config, {"manager_feedback": "approve"})
        result = await graph.ainvoke(None, config)
        return graph, config, result

    async def test_main_path_persists_courses_and_feedback(self):
        _, _, result = await self._run_to_publish("run-main")

        self.assertEqual(result["publish_status"], DeliveryStatus.DELIVERED)
        self.assertGreater(len(result["valid_courses"]), 0)
        self.assertGreater(_count(self.conn, "SELECT count(*) FROM courses"), 0)
        self.assertGreater(_count(self.conn, "SELECT count(*) FROM course_evidence"), 0)
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM pending_courses"), 0)
        self.assertEqual(
            _count(self.conn, "SELECT count(*) FROM recommendation_events"),
            len(result["valid_courses"]),
        )

    async def test_courses_reach_the_cache_only_after_approval(self):
        graph = build_graph()
        config: RunnableConfig = {"configurable": {"thread_id": "run-pending"}}
        await graph.ainvoke(initial_state(QUERY, "cli-user"), config)

        self.assertGreater(_count(self.conn, "SELECT count(*) FROM pending_courses"), 0)
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM courses"), 0)

        graph.update_state(config, {"manager_feedback": "approve"})
        await graph.ainvoke(None, config)

        self.assertGreater(_count(self.conn, "SELECT count(*) FROM courses"), 0)
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM pending_courses"), 0)

    async def test_discard_leaves_the_cache_empty_and_clears_the_staging(self):
        graph = build_graph()
        config: RunnableConfig = {"configurable": {"thread_id": "run-discard-pending"}}
        await graph.ainvoke(initial_state(QUERY, "cli-user"), config)
        self.assertGreater(_count(self.conn, "SELECT count(*) FROM pending_courses"), 0)

        graph.update_state(config, {"manager_feedback": "discard"})
        await graph.ainvoke(None, config)

        self.assertEqual(_count(self.conn, "SELECT count(*) FROM courses"), 0)
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM pending_courses"), 0)

    async def test_feedback_for_unknown_user_creates_user_and_records_events(self):
        self.conn.execute("TRUNCATE users CASCADE")

        _, _, result = await self._run_to_publish("run-new-user")

        self.assertEqual(_count(self.conn, "SELECT count(*) FROM users WHERE id = 'cli-user'"), 1)
        self.assertEqual(
            _count(self.conn, "SELECT count(*) FROM recommendation_events"),
            len(result["valid_courses"]),
        )

    async def test_write_failure_is_raised_and_leaves_no_partial_rows(self):
        graph = build_graph()
        config = _thread("run-write-fail")
        await graph.ainvoke(initial_state(QUERY, "cli-user"), config)
        graph.update_state(config, {"manager_feedback": "approve"})
        self.conn.execute("ALTER TABLE recommendation_events ADD CONSTRAINT no_events CHECK (false)")
        self.addCleanup(
            self.conn.execute, "ALTER TABLE recommendation_events DROP CONSTRAINT no_events"
        )

        with self.assertRaises(psycopg.errors.CheckViolation):
            await graph.ainvoke(None, config)

        self.assertEqual(graph.get_state(config).next, ("record_review_outcome",))
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM recommendation_events"), 0)

    async def test_replay_from_checkpoint_does_not_duplicate_writes(self):
        graph, config, _ = await self._run_to_publish("run-replay")

        events = _count(self.conn, "SELECT count(*) FROM recommendation_events")
        evidence = _count(self.conn, "SELECT count(*) FROM course_evidence")
        self.assertGreater(events, 0)

        replay_points = [
            snap
            for snap in graph.get_state_history(config)
            if snap.next in {("record_review_outcome",), ("course_research",)}
        ]
        self.assertEqual(len(replay_points), 2)
        for snap in replay_points:
            await graph.ainvoke(None, snap.config)

        self.assertEqual(
            _count(self.conn, "SELECT count(*) FROM recommendation_events"), events
        )
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM course_evidence"), evidence)

    async def test_replay_from_subgraph_checkpoint_reruns_only_that_node(self):
        saver = memory_saver()
        graph = build_graph(checkpointer=saver)
        config = _thread("run-sub")
        await graph.ainvoke(initial_state(QUERY, "cli-user"), config)
        before = _view(graph.get_state(config).values)
        staged_before = _count(self.conn, "SELECT count(*) FROM pending_courses")

        snapshot = await _subgraph_snapshot(graph, saver, "run-sub", "save_verified_courses")
        with _StageCalls() as calls:
            await graph.ainvoke(None, snapshot.config)

        self.assertEqual(calls.count, 1)
        self.assertEqual(graph.get_state(config).next, ("await_human_review",))
        self.assertEqual(_view(graph.get_state(config).values), before)
        self.assertEqual(
            _count(self.conn, "SELECT count(*) FROM pending_courses"), staged_before
        )

    async def test_durable_checkpointer_replay_from_fresh_graph_then_publish(self):
        with self.assertNoLogs("langgraph.checkpoint.serde.jsonplus", "WARNING"):
            await self._durable_replay_then_publish()

    async def _durable_replay_then_publish(self):
        thread_id = f"run-durable-{uuid.uuid4().hex[:8]}"
        config = _thread(thread_id)
        async with _durable_saver() as saver:
            await saver.setup()
            first = build_graph(checkpointer=saver)
            await first.ainvoke(initial_state(QUERY, "cli-user"), config)
            before = _view((await first.aget_state(config)).values)
        evidence = _count(self.conn, "SELECT count(*) FROM course_evidence")

        async with _durable_saver() as saver:
            second = build_graph(checkpointer=saver)
            snapshot = await _subgraph_snapshot(second, saver, thread_id, "save_verified_courses")
            with _StageCalls() as calls:
                await second.ainvoke(None, snapshot.config)

            self.assertEqual(calls.count, 1)
            replayed = await second.aget_state(config)
            self.assertEqual(replayed.next, ("await_human_review",))
            self.assertEqual(_view(replayed.values), before)
            self.assertEqual(
                _count(self.conn, "SELECT count(*) FROM course_evidence"), evidence
            )

            await second.aupdate_state(config, {"manager_feedback": "approve"})
            result = await second.ainvoke(None, config)

        self.assertEqual(result["publish_status"], DeliveryStatus.DELIVERED)
        self.assertEqual(
            _count(self.conn, "SELECT count(*) FROM recommendation_events"),
            len(result["valid_courses"]),
        )

    async def test_durability_modes_differ_in_checkpoint_granularity_not_in_resume(self):
        counts = {}
        for mode in ("sync", "async", "exit"):
            with self.subTest(mode=mode), patch.dict(RETRY_SETTINGS, FAST_RETRY):
                counts[mode] = await self._fail_then_resume(mode)
        self.assertGreater(counts["sync"], 10)
        self.assertGreater(counts["async"], 10)
        self.assertLessEqual(counts["exit"], 3)

    async def _fail_then_resume(self, mode: str) -> int:
        thread_id = f"run-{mode}-{uuid.uuid4().hex[:8]}"
        config = _thread(thread_id)
        validator_calls = []
        real_validator = research_module.evidence_validator_node
        real_stage = cache_nodes.stage_courses
        outage = {"active": True}

        def validator(state):
            validator_calls.append(1)
            return real_validator(state)

        def stage(*args, **kwargs):
            if outage["active"]:
                raise ConnectionError("db unavailable")
            return real_stage(*args, **kwargs)

        with patch.object(research_module, "evidence_validator_node", validator), patch.object(
            cache_nodes, "stage_courses", stage
        ):
            async with _durable_saver() as saver:
                await saver.setup()
                graph = build_graph(checkpointer=saver)
                with self.assertRaises(ConnectionError):
                    await graph.ainvoke(initial_state(QUERY, "cli-user"), config, durability=mode)
                written = len([c async for c in saver.alist(config)])

                outage["active"] = False
                await graph.ainvoke(None, config, durability=mode)
                self.assertEqual((await graph.aget_state(config)).next, ("await_human_review",))

        self.assertEqual(len(validator_calls), 1)
        return written

    async def test_interrupt_inside_subgraph_pauses_resumes_and_replays(self):
        saver = memory_saver()
        graph = build_graph(
            checkpointer=saver,
            research_compile_kwargs={"interrupt_before": ["save_verified_courses"]},
        )
        config = _thread("run-mid")
        await graph.ainvoke(initial_state(QUERY, "cli-user"), config)

        paused = graph.get_state(config, subgraphs=True)
        self.assertEqual(paused.next, ("course_research",))
        self.assertEqual(paused.tasks[0].state.next, ("save_verified_courses",))
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM pending_courses"), 0)

        await graph.ainvoke(None, config)
        self.assertEqual(graph.get_state(config).next, ("await_human_review",))
        self.assertGreater(_count(self.conn, "SELECT count(*) FROM pending_courses"), 0)
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM courses"), 0)
        staged = _count(self.conn, "SELECT count(*) FROM pending_courses")

        snapshot = await _subgraph_snapshot(graph, saver, "run-mid", "save_verified_courses")
        await graph.ainvoke(None, snapshot.config)
        self.assertEqual(_count(self.conn, "SELECT count(*) FROM pending_courses"), staged)


if __name__ == "__main__":
    unittest.main()
