from types import SimpleNamespace

from costflow.app.controllers.navigation import NavigationMixin
from costflow.app.main_window import MainWindow


def test_cloud_project_uuid_double_click_uses_main_window_scope():
    calls = []
    grid = object()
    project_id = "b8e63ce7-0036-490e-9ce0-f418239f1874"

    class Window(NavigationMixin):
        _v2_dyn_grid = grid

        def _v2_cloud_authority_active(self):
            return True

        def _v2_grid_row_values_for_context(self, row_id, *, grid):
            assert row_id == project_id and grid is self._v2_dyn_grid
            return {"project_id": project_id, "summary_project_name": "Project A"}

        def _nav_narrow_view_chosen(self, mode, sub_mode):
            calls.append((self._nav_pending_scope, self._nav_narrow_label, mode, sub_mode))

    window = Window()
    window.lbl_table_hint = SimpleNamespace(setText=lambda text: calls.append(text))
    MainWindow._v2_on_row_double_clicked(window, project_id, "summary_project_name", grid=grid)
    scope, name, mode, sub_mode = calls[0]
    assert scope.scope_type == "project_id" and scope.keys() == (project_id,)
    assert (name, mode, sub_mode) == ("Project A", "cost_code", "")
