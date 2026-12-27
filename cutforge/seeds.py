"""Resolve procedural random streams before writing or hashing a JSON plan."""
from copy import deepcopy

MAX_SEED = (1 << 31) - 1


def fixed(value, operation):
    """An animated control would make the seed depend on timeline interpolation."""
    # Preserve the effective value of legacy scalar controls. Earlier projects
    # rounded a film seed at sampling time, including Python's tie-to-even rule.
    if operation == 'grain' and type(value) is float and 0 <= value <= MAX_SEED:
        value = round(value)
    if type(value) is not int or not 0 <= value <= MAX_SEED:
        raise ValueError(f'{operation}.seed must be a fixed integer from 0 through {MAX_SEED}')
    return value


def normalize(project):
    """Copy a project or scene, making its legacy deterministic defaults explicit.

    Resolve grain also inside nested compositions and disabled nodes. Seed zero
    preserves the original PCG64 stream and the procedural scene's lattice.
    """
    if not isinstance(project, dict):
        raise ValueError('Expected a JSON project or scene')
    result = deepcopy(project)

    def visit(value):
        if isinstance(value, dict):
            if value.get('op') in ('grain','gate_weave'):
                value['seed'] = fixed(value.get('seed', 0), value['op'])
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    if 'camera' in result and 'objects' in result:
        result['seed'] = fixed(result.get('seed', 0), 'scene')
    visit(result)
    return result
