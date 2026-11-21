from __future__ import annotations

from . import image, record, rules, selfcheck, spec, validate


def run(commands, tests: bool = True) -> rules.Report:
    root = spec.REPO_ROOT
    report = rules.Report(root, ".")
    selfcheck.check(report, root, commands)
    image.check(report, spec.IMAGE_DIR)
    image_name = image.name()
    for task_dir in spec.all_tasks(root):
        report.extend(validate.validate(task_dir, root))
        record.check(report, task_dir, image_name)
    if tests:
        selfcheck.check_tests(report, root)
    return report
