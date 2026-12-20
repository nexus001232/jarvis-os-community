from datetime import datetime, timezone
import unittest
from unittest.mock import Mock
from uuid import UUID

from jarvis_os.tasks import TaskError, TaskService, TaskStore


class TaskServiceTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock(spec=TaskStore)
        self.service = TaskService(self.store)

    def test_add_trims_title_and_normalizes_due_time(self):
        self.assertIs(
            self.service.add("  Read chapter  ", "2026-12-01T19:00:00+08:00"),
            self.store.add.return_value,
        )
        task_id, title, due = self.store.add.call_args.args
        self.assertIsInstance(task_id, UUID)
        self.assertEqual(title, "Read chapter")
        self.assertEqual(due, datetime(2026, 12, 1, 11, tzinfo=timezone.utc))

    def test_add_accepts_undated_task(self):
        self.service.add("Read chapter")
        self.assertIsNone(self.store.add.call_args.args[2])

    def test_rejects_invalid_titles_before_storage(self):
        for title in ("", "  ", "a" * 201, "two\nlines", "escape\x1b"):
            with self.subTest(title=title), self.assertRaises(TaskError):
                self.service.add(title)
        self.store.add.assert_not_called()

    def test_rejects_invalid_dates_before_storage(self):
        for due in ("", "2026-12-01", "2026-12-01T18:00", "2026-02-29T18:00Z",
                    "2026-12-01T18:00+00:99", "0001-01-01T00:00+01:00"):
            with self.subTest(due=due), self.assertRaises(TaskError):
                self.service.add("Read chapter", due)
        self.store.add.assert_not_called()

    def test_rejects_invalid_id_before_storage(self):
        with self.assertRaises(TaskError):
            self.service.complete("abc")
        self.store.complete.assert_not_called()

    def test_reschedule_passes_parsed_values_to_storage(self):
        task_id = UUID("af9fc328-0dc2-4726-81d3-38893638e25e")
        self.service.reschedule(str(task_id), "2026-12-01T11:00Z")
        self.store.reschedule.assert_called_once_with(
            task_id, datetime(2026, 12, 1, 11, tzinfo=timezone.utc)
        )
