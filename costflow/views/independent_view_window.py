"""A full view window borrowing the main window's authenticated resources."""

from PyQt6.QtCore import Qt

from costflow.app.main_window import MainWindow


class IndependentViewWindow(MainWindow):
    def __init__(self, owner):
        super().__init__()
        self._v2_view_owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._v2_close_confirmation_granted = True

    def _v2_bind_business_api_session_callbacks(self):
        pass  # Shared cloud clients retain the login owner's callbacks.

    def _v2_handle_cloud_auth_failure(self, error):
        self._v2_view_owner._v2_handle_cloud_auth_failure(error)

    def _v2_stop_presence(self, **kwargs):
        pass  # Closing a view must not mark this desktop session offline.

    def _v2_on_cloud_session_boundary(self, ready):
        if not self.__dict__.get("_v2_view_close_requested"):
            super()._v2_on_cloud_session_boundary(ready)

    def _v2_flush_presence_warning(self):
        if not self.__dict__.get("_v2_view_close_requested"):
            super()._v2_flush_presence_warning()

    def _v2_logout(self):
        self._v2_view_owner._v2_logout()

    def _v2_manual_check_update(self):
        self._v2_view_owner._v2_manual_check_update()

    def _v2_persist_active_filters(self):
        pass  # This window's filters are independent of the saved main workspace.

    def _v2_flush_active_filters(self):
        pass

    def _v2_local_display_pref_set(self, key, value):
        pass  # Keep this window's freeze/layout choices out of the main defaults.

    def closeEvent(self, event):
        # The login owner keeps this object alive until its own workers finish.
        # Hide immediately so cleanup never exposes a misleading session-ended
        # page in the view the user has just closed.
        self._v2_view_close_requested = True
        self.hide()
        super().closeEvent(event)
        if event.isAccepted():
            children = self._v2_view_owner.__dict__.get("_v2_independent_views", [])
            if self in children:
                children.remove(self)
