import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import _control_plane
import _workline_layout


SNAPSHOT = {
    "projects": [{
        "project_key": "hsf",
        "goals": [{
            "goal_id": "goal::contract",
            "title": "对外接口契约与资源建模",
            "members": [
                {"family_id": "openapi"},
                {"family_id": "duct"},
            ],
        }],
        "independent_family_ids": ["gateway", "triple"],
    }],
    "ordering": {"family_ids_by_project": {
        "hsf": ["openapi", "duct", "gateway", "triple"],
    }},
}


class WorklineLayoutReducerTest(unittest.TestCase):
    def test_card_on_grouped_card_creates_a_new_pair(self):
        state = _workline_layout.seed_from_snapshot(SNAPSHOT)
        updated = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "gateway", "target_family_id": "openapi",
            "position": "after", "new_group_id": "goal::gateway-pair",
        })
        project = updated["projects"]["hsf"]
        self.assertEqual(project["groups"][0]["family_ids"], ["duct"])
        self.assertEqual(
            project["groups"][1]["family_ids"],
            ["openapi", "gateway"],
        )
        self.assertEqual(project["independent_family_ids"], ["triple"])

    def test_card_on_workline_header_joins_the_existing_group(self):
        state = _workline_layout.seed_from_snapshot(SNAPSHOT)
        updated = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "gateway", "target_group_id": "goal::contract",
            "index": 1,
        })
        self.assertEqual(
            updated["projects"]["hsf"]["groups"][0]["family_ids"],
            ["openapi", "gateway", "duct"],
        )

    def test_cards_from_two_existing_groups_can_form_a_third_group(self):
        state = {"version": 1, "projects": {"hsf": {
            "groups": [
                {"id": "one", "title": "一", "family_ids": ["a", "b"]},
                {"id": "two", "title": "二", "family_ids": ["c", "d"]},
            ],
            "independent_family_ids": [],
        }}}
        updated = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "a", "target_family_id": "c",
            "new_group_id": "three", "naming_token": "name::three",
        })
        groups = updated["projects"]["hsf"]["groups"]
        self.assertEqual(groups[0]["family_ids"], ["b"])
        self.assertEqual(groups[1]["family_ids"], ["d"])
        self.assertEqual(groups[2]["family_ids"], ["c", "a"])
        self.assertEqual(groups[2]["naming_state"], "pending")

    def test_card_on_card_inside_one_group_still_forms_a_new_pair(self):
        state = {"version": 1, "projects": {"hsf": {
            "groups": [{"id": "one", "title": "一",
                        "family_ids": ["a", "b", "c"]}],
            "independent_family_ids": [],
        }}}
        updated = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "a", "target_family_id": "c",
            "new_group_id": "pair",
        })
        groups = updated["projects"]["hsf"]["groups"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["family_ids"], ["b"])
        self.assertEqual(groups[1]["family_ids"], ["c", "a"])

    def test_exact_two_card_workline_is_not_recreated(self):
        state = {"version": 1, "projects": {"hsf": {
            "groups": [{"id": "one", "title": "稳定工作线",
                        "family_ids": ["a", "b"]}],
            "independent_family_ids": [],
        }}}
        updated = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "a", "target_family_id": "b",
            "new_group_id": "redundant",
        })
        self.assertEqual(updated, _workline_layout.normalize(state))

    def test_card_on_independent_card_creates_flat_group(self):
        state = _workline_layout.seed_from_snapshot(SNAPSHOT)
        updated = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "gateway", "target_family_id": "triple",
            "new_group_id": "goal::diagnosis",
            "new_group_title": "问题定位与诊断",
        })
        self.assertEqual(updated["projects"]["hsf"]["groups"][1], {
            "id": "goal::diagnosis", "title": "问题定位与诊断",
            "outcome": "", "family_ids": ["triple", "gateway"],
        })

    def test_family_and_group_order_are_independent_commands(self):
        state = _workline_layout.seed_from_snapshot(SNAPSHOT)
        state = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "gateway", "target_family_id": "triple",
            "new_group_id": "goal::diagnosis",
        })
        state = _workline_layout.apply_intent(state, {
            "action": "reorder_group", "project_key": "hsf",
            "group_id": "goal::diagnosis", "index": 0,
        })
        state = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "gateway", "target_group_id": "goal::diagnosis",
            "index": 0,
        })
        project = state["projects"]["hsf"]
        self.assertEqual(project["groups"][0]["id"], "goal::diagnosis")
        self.assertEqual(project["groups"][0]["family_ids"], ["gateway", "triple"])

    def test_forward_insertion_lines_use_pre_removal_indexes(self):
        state = {"version": 1, "projects": {"hsf": {
            "groups": [
                {"id": "one", "title": "一", "family_ids": ["a", "b", "c"]},
                {"id": "two", "title": "二", "family_ids": ["d", "e"]},
                {"id": "three", "title": "三", "family_ids": ["f", "g"]},
            ],
            "independent_family_ids": [],
        }}}
        state = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "a", "target_group_id": "one", "index": 3,
        })
        self.assertEqual(
            state["projects"]["hsf"]["groups"][0]["family_ids"],
            ["b", "c", "a"],
        )
        state = _workline_layout.apply_intent(state, {
            "action": "reorder_group", "project_key": "hsf",
            "group_id": "one", "index": 3,
        })
        self.assertEqual(
            [group["id"] for group in state["projects"]["hsf"]["groups"]],
            ["two", "three", "one"],
        )

    def test_group_reorder_uses_visible_neighbour_across_hidden_memories(self):
        state = {"version": 1, "projects": {"hsf": {
            "groups": [
                {"id": "hidden-a", "title": "旧线 A", "family_ids": []},
                {"id": "one", "title": "一", "family_ids": ["a"]},
                {"id": "hidden-b", "title": "旧线 B", "family_ids": []},
                {"id": "two", "title": "二", "family_ids": ["b"]},
            ],
            "independent_family_ids": [],
        }}}
        state = _workline_layout.apply_intent(state, {
            "action": "reorder_group", "project_key": "hsf",
            "group_id": "two", "before_group_id": "one", "index": 0,
        })
        groups = state["projects"]["hsf"]["groups"]
        visible = [group["id"] for group in groups if group["family_ids"]]
        self.assertEqual(visible, ["two", "one"])
        self.assertEqual(
            {group["id"] for group in groups if not group["family_ids"]},
            {"hidden-a", "hidden-b"},
        )

    def test_project_reset_preserves_other_projects(self):
        state = {"version": 1, "projects": {
            "hsf": {"groups": [{"id": "one", "title": "一",
                                  "family_ids": ["a", "b"]}],
                    "independent_family_ids": []},
            "stray": {"groups": [], "independent_family_ids": ["c"]},
        }}
        updated = _workline_layout.apply_intent(state, {
            "action": "reset_project", "project_key": "hsf",
        })
        self.assertNotIn("hsf", updated["projects"])
        self.assertEqual(updated["projects"]["stray"], state["projects"]["stray"])

    def test_new_group_name_is_completed_only_by_its_exact_token(self):
        state = _workline_layout.seed_from_snapshot(SNAPSHOT)
        state = _workline_layout.apply_intent(state, {
            "action": "move_family", "project_key": "hsf",
            "family_id": "gateway", "target_family_id": "triple",
            "new_group_id": "goal::new", "new_group_title": "新工作线",
            "naming_token": "workline-name::one",
        })
        group = state["projects"]["hsf"]["groups"][1]
        self.assertEqual(group["naming_state"], "pending")
        with self.assertRaisesRegex(ValueError, "no longer current"):
            _workline_layout.apply_intent(state, {
                "action": "complete_group_naming", "project_key": "hsf",
                "group_id": "goal::new", "naming_token": "stale",
                "title": "问题诊断",
            })
        state = _workline_layout.apply_intent(state, {
            "action": "complete_group_naming", "project_key": "hsf",
            "group_id": "goal::new", "naming_token": "workline-name::one",
            "title": "问题诊断",
        })
        group = state["projects"]["hsf"]["groups"][1]
        self.assertEqual(group["title"], "问题诊断")
        self.assertNotIn("naming_state", group)
        self.assertNotIn("naming_token", group)


class WorklineLayoutStoreTest(unittest.TestCase):
    def test_first_command_seeds_and_commits_one_revisioned_event(self):
        with tempfile.TemporaryDirectory() as directory:
            store = _control_plane.Store(Path(directory) / "control.sqlite")
            store.initialize(allow_migrate=True)
            state = store.apply_workline_layout_intent({
                "action": "move_family", "project_key": "hsf",
                "family_id": "gateway", "target_group_id": "goal::contract",
                "index": 1,
            }, seed_snapshot=SNAPSHOT, expected_revision=0,
               event_id="workline-test::1")
            self.assertEqual(state["revision"], 1)
            group = state["structure"]["projects"]["hsf"]["groups"][0]
            self.assertEqual(group["family_ids"], ["openapi", "gateway", "duct"])
            repeated = store.apply_workline_layout_intent({
                "action": "move_family", "project_key": "hsf",
                "family_id": "gateway", "target_group_id": "goal::contract",
                "index": 1,
            }, seed_snapshot=SNAPSHOT, expected_revision=0,
               event_id="workline-test::1")
            self.assertEqual(repeated["revision"], 1)
            with store.connection() as connection:
                count = connection.execute(
                    "SELECT count(*) FROM events WHERE type='WorklineLayoutChanged'"
                ).fetchone()[0]
            self.assertEqual(count, 1)

            # Project-tier reset shares the stream but must not erase groups.
            reset = store.apply_project_layout(
                reset=True, expected_revision=state["revision"],
                event_id="project-layout-reset::workline-test",
            )
            self.assertIn("worklines", reset["project_layout"])
            self.assertEqual(
                store.workline_layout()["structure"]["projects"]["hsf"]
                ["groups"][0]["family_ids"],
                ["openapi", "gateway", "duct"],
            )

    def test_store_requests_ai_name_only_for_a_new_group(self):
        with tempfile.TemporaryDirectory() as directory:
            store = _control_plane.Store(Path(directory) / "control.sqlite")
            store.initialize(allow_migrate=True)
            state = store.apply_workline_layout_intent({
                "action": "move_family", "project_key": "hsf",
                "family_id": "gateway", "target_family_id": "triple",
                "request_ai_name": True,
            }, seed_snapshot=SNAPSHOT, expected_revision=0,
               event_id="workline-name-test::create")
            group_id = state["created_group_id"]
            self.assertTrue(group_id)
            group = next(group for group in
                         state["structure"]["projects"]["hsf"]["groups"]
                         if group["id"] == group_id)
            self.assertEqual(group["title"], "新工作线")
            self.assertEqual(group["naming_state"], "pending")
            self.assertEqual(group["naming_token"], state["naming_token"])


if __name__ == "__main__":
    unittest.main()
