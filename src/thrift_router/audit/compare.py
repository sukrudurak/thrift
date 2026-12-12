"""
compare.py - the v0.3 `thrift-router compare` command, now running on the benchmark.

    thrift-router compare --inputs inputs.jsonl --models opus,sonnet [--system prompt.txt]

The first model is treated as your current setup (the baseline). Inputs with
"expected" values are checked deterministically. Without them, answers are
inconclusive unless judging is on: then each answer is graded on its own with
the source input (never against the current model's answer), and the judging
cost is shown separately.
"""

from ..benchmark import load_spec, run_benchmark


def run_compare(source, model_names, system="", prompt=None, max_usd=1.0, judge=True,
                demo=False, out=None, effort=None, on_event=print, required_checks=None,
                run_options=None):
    models = [m.strip() for m in model_names.split(",") if m.strip()]
    if len(models) < 2:
        raise ValueError("Give at least two models, current first: --models opus,sonnet")
    spec = load_spec(None, inputs=source)
    if prompt:
        spec["instructions"] = prompt
    spec.update({"name": "Model comparison", "system": system or None, "max_tokens": 4000,
                 "baseline": {"model": models[0], "effort": effort, "max_tokens": 4000},
                 "strategies": ["baseline"] + models[1:], "required_checks": required_checks or [],
                 "judge": {"enabled": judge, "model": models[0]}})
    report, folder = run_benchmark(spec, demo=demo, max_usd=max_usd, out=out or "thrift-compare", on_event=on_event,
                                   **(run_options or {}))
    return report, folder
