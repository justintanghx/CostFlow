"""Validate the bounded public personal history response."""

from copy import deepcopy


def verified_history(value):
    if not isinstance(value, dict) or type(value.get("revision")) is not int or value["revision"] < 0:
        raise ValueError("invalid personal history revision")
    actions = []
    for direction in ("undo", "redo"):
        if not isinstance(value.get(direction), list):
            raise ValueError("invalid personal history actions")
        actions.extend(value[direction])
    if len(actions) > 10:
        raise ValueError("personal history exceeds its bound")
    identities = set()
    for action in actions:
        if not isinstance(action, dict):
            raise ValueError("invalid personal history action")
        identity = action.get("action_id")
        if not isinstance(identity, str) or not identity or len(identity) > 100 or identity in identities:
            raise ValueError("invalid personal history action identity")
        identities.add(identity)
        labels = action.get("description")
        if not isinstance(labels, dict) or any(not isinstance(labels.get(lang), str) or len(labels[lang]) > 1200
                                               for lang in ("zh", "en")):
            raise ValueError("invalid personal history description")
    return deepcopy({"revision": value["revision"], "undo": value["undo"], "redo": value["redo"]})
