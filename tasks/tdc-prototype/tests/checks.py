import public_observation
import regressions


def prepare(ctx):
    public_observation.prepare(ctx)


def digital_prototype(ctx):
    return public_observation.digital_prototype(ctx)


def implemented_timing(ctx):
    return public_observation.implemented_timing(ctx)


def old_workflows(ctx):
    return regressions.old_workflows(ctx)
