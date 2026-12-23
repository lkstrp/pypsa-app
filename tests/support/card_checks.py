"""Checks over a knowledge tree that the reader's per-card parsing does not cover."""

from knowledge import Knowledge, KnowledgeError, MethodScript, Topic
from knowledge.quantities import ANALYSIS_DIR


def citation_errors(handle: Knowledge) -> list[str]:
    """Every method a topic cites resolves, and every method is cited by a topic."""
    model = handle.model
    errors: list[str] = []
    cited: set[str] = set()
    for topic in handle.topics():
        if topic.section is None:
            continue
        for ref in topic.section.methods:
            cited.add(ref.id)
            try:
                handle.method(ref.id)
            except KnowledgeError as exc:
                errors.append(f"topics/{topic.id}/{model}: method {ref.id}: {exc}")
    errors.extend(
        f"methods/{m.id}/{model}: not cited by any topic"
        for m in handle.methods()
        if m.covered and m.id not in cited
    )
    return errors


def reference_errors(handle: Knowledge) -> list[str]:
    """Every id a topic, config, run or recipe names resolves in the tree.

    A topic's `quantities` are in the vocabulary and its `analysis` is a method.
    Two topics that ask the same user-input key ask the same question, since a
    question card is matched to its card by key.
    A method's `script` loads; a topic whose analysis has one fits it: every
    user-input key is one of its `INPUTS`, the topic lists every quantity it
    reads, and a deliverable's file and columns are among its `OUTPUTS`.
    A config's `provides` ids are in the vocabulary and have the model's recipe;
    `based_on` names a config; a run's `config` names a config. Reading the
    recipes checks that each is for a vocabulary id.
    """
    model = handle.model
    errors: list[str] = []
    try:
        vocabulary = {q.id for q in handle.quantities()}
        recipes = {r.id for r in handle.recipes()}
    except KnowledgeError as exc:
        return [f"quantities/{model}: {exc}"]
    methods = {method.id for method in handle.methods()}
    scripts: dict[str, MethodScript] = {}
    for method in sorted(methods):
        try:
            script = handle.method_script(method)
        except KnowledgeError as exc:
            errors.append(f"methods/{method}: {exc}")
            continue
        if script is not None:
            scripts[method] = script
    asked: dict[str, tuple[str, object]] = {}
    for topic in handle.topics():
        where = f"topics/{topic.id}"
        for item in topic.user_inputs:
            first, other = asked.setdefault(item.key, (topic.id, item))
            if other != item:
                errors.append(
                    f"{where}: user input {item.key} differs from the one "
                    f"topics/{first} asks"
                )
        errors.extend(
            f"{where}: quantity {ref.id} is not a quantity"
            for ref in topic.quantities
            if ref.id not in vocabulary
        )
        if topic.analysis is not None and topic.analysis not in methods:
            errors.append(f"{where}: analysis {topic.analysis} is not a method")
        if topic.analysis in scripts:
            errors.extend(
                f"{where}: {error}"
                for error in _script_errors(topic, scripts[topic.analysis])
            )
    configs = {config.id: config for config in handle.configs()}
    for config in configs.values():
        where = f"configs/{config.id}/{model}"
        if config.based_on is not None and config.based_on not in configs:
            errors.append(f"{where}: based_on {config.based_on} is not a config")
        for quantity in config.provides or []:
            if quantity not in vocabulary:
                errors.append(f"{where}: provides {quantity}, not a quantity")
            elif quantity not in recipes:
                errors.append(f"{where}: provides {quantity}, which has no recipe")
    errors.extend(
        f"runs/{run.id}/{model}: config {run.config} is not a config"
        for run in handle.runs()
        if run.config not in configs
    )
    return errors


def _script_errors(topic: Topic, script: MethodScript) -> list[str]:
    """Where a topic's answer and the program of its analysis disagree."""
    errors = [
        f"user input {item.key} is not an input of {script.file}"
        for item in topic.user_inputs
        if item.key not in script.inputs
    ]
    listed = {ref.id for ref in topic.quantities}
    errors.extend(
        f"{script.file} reads {quantity}, which the topic does not list"
        for quantity in script.quantities
        if quantity not in listed
    )
    results = f"{ANALYSIS_DIR}/results/"
    for item in topic.deliverables:
        if item.file is None:
            continue
        name = item.file.removeprefix(results)
        if not item.file.startswith(results) or name not in script.outputs:
            errors.append(
                f"deliverable {item.id}: {item.file} is not an output of {script.file}"
            )
            continue
        columns = list(item.columns)
        if item.chart is not None:
            query = item.chart.query
            columns += [query.get("x"), query.get("series"), query.get("value")]
            columns += [item.chart.facet, *query.get("filters", {})]
        errors.extend(
            f"deliverable {item.id}: {name} has no column {column}"
            for column in columns
            if column is not None and column not in script.outputs[name]
        )
    return errors
