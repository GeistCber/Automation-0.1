"""JSON primitives shared by the registered job contracts and the tool envelope."""

TEXT = {"type": "string", "minLength": 1}


def obj(fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }
