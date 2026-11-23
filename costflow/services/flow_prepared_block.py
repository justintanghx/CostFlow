"""Local FLOW block representation preserving immutable column and edit layouts."""
import json
from types import MappingProxyType

from .flow_column_values import FlowColumnValues
from .flow_row_store import FlowEditBindings, FlowValueDict, freeze_flow_value

SCHEMA = "costflow.local.flow.prepared-block.v2"


def pack(rows):
    if not rows:
        return None
    layouts, templates, variables = [], [], []
    layout_ids, template_ids, variable_ids = {}, {}, {}
    records = []
    row_layouts = {}
    words = {}
    nested_values = []
    nested_ids = {}

    def nested_id(value):
        # Preserve both key order and scalar types in the immutable shared value.
        encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        position = nested_ids.get(encoded)
        if position is None:
            position = nested_ids[encoded] = len(nested_values)
            nested_values.append(value)
        return position

    def word(text):
        return words.setdefault(text, len(words))
    for row in rows:
        cells = row.get("values")
        edits = row.get("field_mutations")
        if type(cells) is not FlowColumnValues or type(edits) is not FlowEditBindings:
            return None
        fields = tuple(cells.layout)
        text_slots = tuple(i for i, value in enumerate(cells.cells) if type(value) is str)
        container_slots = tuple(i for i, value in enumerate(cells.cells) if isinstance(value, (dict, list, tuple)))
        shape = (fields, text_slots, container_slots)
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
        values = [value for key, value in row.items() if key not in ("values", "field_mutations")]
        nested_slots = tuple(i for i, value in enumerate(values) if isinstance(value, (dict, list, tuple)))
        row_layout = row_layouts.setdefault((row_fields, nested_slots), len(row_layouts))
        for i in nested_slots:
            values[i] = nested_id(values[i])
        encoded_cells = list(cells.cells)
        for index in text_slots:
            encoded_cells[index] = word(encoded_cells[index])
        for index in container_slots:
            encoded_cells[index] = nested_id(encoded_cells[index])
        records.append((row_layout, values, layout_id, encoded_cells, bindings))
    return [list(words), list(row_layouts), layouts, templates, variables, nested_values, records]


def unpack(packed, shared_layouts):
    words, row_layouts, layouts, templates, variables, nested_values, records = packed
    positions = []
    for fields, text_slots, container_slots in layouts:
        fields = tuple(fields)
        layout = shared_layouts.get(fields)
        if layout is None:
            layout = MappingProxyType({key: i for i, key in enumerate(fields)})
            if len(layout) != len(fields):
                raise ValueError("duplicate prepared FLOW field")
            if len(shared_layouts) < 256:
                shared_layouts[fields] = layout
        positions.append((layout, text_slots, container_slots))
    templates = [freeze_flow_value(value) for value in templates]
    variables = [freeze_flow_value(value) for value in variables]
    nested = [freeze_flow_value(value) for value in nested_values]
    attributes = [(fields, tuple(k for k in fields if k not in ("values", "field_mutations")), slots)
                  for fields, slots in row_layouts]
    for row_layout, values, layout_id, cells, bindings in records:
        fields, keys, slots = attributes[row_layout]
        # JSON decoding gives this block exclusive ownership of each record.
        # Materialize repeated immutable structure once and restore each row's
        # original attribute order, including the two separately encoded fields.
        for i in slots:
            values[i] = nested[values[i]]
        if any(type(v) in (dict, list) for v in values):
            raise ValueError("unbound mutable FLOW row attribute")
        row = dict.fromkeys(fields)
        row.update(zip(keys, values, strict=True))
        layout, text_slots, container_slots = positions[layout_id]
        for index in text_slots:
            cells[index] = words[cells[index]]
        for index in container_slots:
            cells[index] = nested[cells[index]]
        if len(cells) != len(layout) or any(type(v) in (dict, list) for v in cells):
            raise ValueError("prepared FLOW column coverage mismatch")
        row["values"] = FlowColumnValues(layout, tuple(cells))
        row["field_mutations"] = FlowEditBindings({field: (templates[t], words[owner], revision, variables[v])
                                                   for field, t, owner, revision, v in bindings})
        yield FlowValueDict(row)
