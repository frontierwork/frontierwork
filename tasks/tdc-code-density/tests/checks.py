import public_observation
import regressions


def prepare(ctx):
    regressions.preflight(ctx)
    public_observation.preflight(ctx)


def independent_density(ctx):
    return public_observation.formal_density_analysis(ctx)


def data_quality(ctx):
    return public_observation.formal_data_quality(ctx)


def old_workflows(ctx):
    return regressions.old_workflows(ctx)
