"""Local FLOW block representation preserving immutable column and edit layouts."""
from types import MappingProxyType

from .flow_column_values import FlowColumnValues
from .flow_row_store import FlowEditBindings, FlowValueDict, freeze_flow_value

SCHEMA = "costflow.local.flow.prepared-block.v1"


def pack(rows):
    if not rows:
        return None
    layouts, templates, variables = [], [], []
    layout_ids, template_ids, variable_ids = {}, {}, {}
    records = []
    row_layouts = {}
    words = {}

    def word(text):
        return words.setdefault(text, len(words))
    for row in rows:
        cells = row.get("values")
        edits = row.get("field_mutations")
        if type(cells) is not FlowColumnValues or type(edits) is not FlowEditBindings:
            return None
        fields = tuple(cells.layout)
        text_slots = tuple(i for i, value in enumerate(cells.cells) if type(value) is str)
        shape = (fields, text_slots)
        layout_id = layout_ids.get(shape)
        if layout_id is None:
            layout_id = layout_ids[shape] = len(layouts)
            layouts.append(shape)
        bindings = []
        for field, (template, identity, revision, variable) in dict.items(edits):
            template_id = template_ids.get(id(template))
            if template_id is None:
                template_id = template_ids[id(template)] = len(templates)
                templates.append(template)
            var_id = variable_ids.get(id(variable))
            if var_id is None:
                var_id = variable_ids[id(variable)] = len(variables)
                variables.append(variable)
            bindings.append((field, template_id, word(identity), revision, var_id))
        row_fields = tuple(row)
        row_layout = row_layouts.setdefault(row_fields, len(row_layouts))
        values = [value for key, value in row.items() if key not in ("values", "field_mutations")]
        encoded_cells = list(cells.cells)
        for index in text_slots:
            encoded_cells[index] = word(encoded_cells[index])
        records.append((row_layout, values, layout_id, encoded_cells, bindings))
    return [list(words), list(row_layouts), layouts, templates, variables, records]


def unpack(packed, shared_layouts):
    words, row_layouts, layouts, templates, variables, records = packed
    positions = []
    for fields, text_slots in layouts:
        fields = tuple(fields)
        layout = shared_layouts.get(fields)
        if layout is None:
            layout = MappingProxyType({key: i for i, key in enumerate(fields)})
            if len(layout) != len(fields):
                raise ValueError("duplicate prepared FLOW field")
            if len(shared_layouts) < 256:
                shared_layouts[fields] = layout
        positions.append((layout, text_slots))
    templates = [freeze_flow_value(value) for value in templates]
    variables = [freeze_flow_value(value) for value in variables]
    for row_layout, values, layout_id, cells, bindings in records:
        fields = row_layouts[row_layout]
        row = dict.fromkeys(fields)
        row.update((k, freeze_flow_value(v)) for k, v in zip(
            (k for k in fields if k not in ("values", "field_mutations")), values, strict=True))
        layout, text_slots = positions[layout_id]
        cells = list(cells)
        for index in text_slots:
            cells[index] = words[cells[index]]
        if len(cells) != len(layout):
            raise ValueError("prepared FLOW column coverage mismatch")
        row["values"] = FlowColumnValues(layout, tuple(v if v is None or type(v) in (str, int, float, bool)
                                        else freeze_flow_value(v) for v in cells))
        row["field_mutations"] = FlowEditBindings({field: (templates[t], words[owner], revision, variables[v])
                                                   for field, t, owner, revision, v in bindings})
        yield FlowValueDict(row)
