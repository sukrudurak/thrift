"""
pyscan.py - call-level analysis of Python model calls.

Python files are parsed (not run), so every conclusion is about one specific
call and carries its evidence level:
  direct      seen in the call's own arguments
  resolved    followed to a module-level constant in the same file
  file-clue   seen elsewhere in the file only (never used to clear a call)
  unresolved  the value comes from a parameter, variable or wrapper we can't follow
"""

import ast
import re

SDK_METHODS = {
    ("messages", "create"): "Anthropic SDK", ("messages", "stream"): "Anthropic SDK",
    ("batches", "create"): "Anthropic SDK (batch)",
    ("completions", "create"): "OpenAI SDK", ("responses", "create"): "OpenAI SDK",
    ("images", "generate"): "OpenAI images/audio", ("speech", "create"): "OpenAI images/audio",
}
SIMPLE_WORDS = re.compile(r"classif|translat|summar|format|extract|valid|check|tag|label|title|caption|moderat|"
                          r"detect|score|categor|sentiment|keyword|rename|spell|grammar|route|sort|parse|invoice",
                          re.I)


def _attr_chain(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return list(reversed(parts))


class _Parents(ast.NodeVisitor):
    def __init__(self):
        self.parent = {}

    def generic_visit(self, node):
        for child in ast.iter_child_nodes(node):
            self.parent[child] = node
        super().generic_visit(node)


def _constants(tree):
    """Module-level NAME = <literal> assignments."""
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            out[node.targets[0].id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            out[node.target.id] = node.value
    return out


def _literal_text_len(node, constants, depth=0):
    """Characters of fixed text in a node (following module constants). None if unknown."""
    if depth > 4 or node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return len(node.value)
    if isinstance(node, ast.Name) and node.id in constants:
        return _literal_text_len(constants[node.id], constants, depth + 1)
    if isinstance(node, ast.JoinedStr):
        return sum(len(v.value) for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _literal_text_len(node.left, constants, depth + 1), _literal_text_len(node.right, constants, depth + 1)
        return (a or 0) + (b or 0) if (a is not None or b is not None) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        base = _literal_text_len(node.left, constants, depth + 1)
        times = node.right.value if isinstance(node.right, ast.Constant) and isinstance(node.right.value, int) else None
        return base * times if base is not None and times else base
    if isinstance(node, (ast.List, ast.Tuple)):
        parts = [_literal_text_len(e, constants, depth + 1) for e in node.elts]
        known = [p for p in parts if p is not None]
        return sum(known) if known else None
    if isinstance(node, ast.Dict):
        parts = [_literal_text_len(v, constants, depth + 1) for v in node.values]
        known = [p for p in parts if p is not None]
        return sum(known) if known else None
    return None


def _contains_key(node, key, constants, depth=0):
    """Is a dict key (like 'cache_control') present in this node, following module constants?"""
    if node is None or depth > 4:
        return False, None
    for sub in ast.walk(node):
        if isinstance(sub, ast.Dict):
            for k in sub.keys:
                if isinstance(k, ast.Constant) and k.value == key:
                    return True, "direct" if depth == 0 else "resolved"
        if isinstance(sub, ast.keyword) and sub.arg == key:
            return True, "direct" if depth == 0 else "resolved"
        if isinstance(sub, ast.Name) and sub.id in constants and sub is not node:
            found, _ = _contains_key(constants[sub.id], key, constants, depth + 1)
            if found:
                return True, "resolved"
    if isinstance(node, ast.Name) and node.id in constants:
        found, _ = _contains_key(constants[node.id], key, constants, depth + 1)
        if found:
            return True, "resolved"
    return False, None


def _names(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} if node is not None else set()


def analyse_file(path, relpath, text):
    """Return a list of call-site dictionaries for one Python file."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    walker = _Parents()
    walker.visit(tree)
    parent = walker.parent
    constants = _constants(tree)
    file_has_cache = "cache_control" in text
    file_has_batch = bool(re.search(r"batches\.create", text))
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    sites = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        chain = _attr_chain(node.func)
        provider = SDK_METHODS.get(tuple(chain[-2:])) if len(chain) >= 2 else None
        if not provider and chain[-1:] == ["generate_content"]:
            provider = "Google Gemini"
        if not provider:
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        spread = any(k.arg is None for k in node.keywords)
        evidence = []

        # enclosing function and loops
        func, loops, endless, capped_loop = None, [], False, False
        cur = node
        while cur in parent:
            cur = parent[cur]
            if isinstance(cur, (ast.For, ast.AsyncFor, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                loops.append(cur)
            if isinstance(cur, ast.While):
                if isinstance(cur.test, ast.Constant) and cur.test.value is True:
                    endless = True
                else:
                    capped_loop = True
                loops.append(cur)
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)) and func is None:
                func = cur
        func_name = func.name if func else "(module level)"
        params = {a.arg for a in func.args.args + func.args.kwonlyargs} if func else set()

        # model
        model, model_level = None, "unresolved"
        m = kw.get("model")
        if isinstance(m, ast.Constant) and isinstance(m.value, str):
            model, model_level = m.value, "direct"
        elif isinstance(m, ast.Name) and m.id in constants and isinstance(constants[m.id], ast.Constant):
            model, model_level = constants[m.id].value, "resolved"
        elif m is None and spread:
            model_level = "unresolved"
        elif m is None:
            model_level = "missing"
        # a wrapper: the model itself is passed in by callers, so this call alone can't tell which model runs
        wrapper = bool(func and ((isinstance(m, ast.Name) and m.id in params) or spread))
        evidence.append(("model", model or ("not set" if model_level == "missing" else "comes from a variable"),
                         model_level))

        # max_tokens
        mt = kw.get("max_tokens")
        max_tokens = mt.value if isinstance(mt, ast.Constant) and isinstance(mt.value, int) else None

        # system prompt size and caching for THIS call
        system_node = kw.get("system") or kw.get("instructions")
        system_chars = _literal_text_len(system_node, constants)
        cached, cache_level = _contains_key(node, "cache_control", constants)
        if not cached and system_node is not None:
            cached, cache_level = _contains_key(system_node, "cache_control", constants)
        changing_first = isinstance(system_node, ast.JoinedStr) and bool(system_node.values) and \
            isinstance(system_node.values[0], ast.FormattedValue)
        if cached:
            evidence.append(("prompt caching", "cache_control on this call", cache_level))
        elif file_has_cache:
            evidence.append(("prompt caching", "not on this call (cache_control appears elsewhere in the file)",
                             "file-clue"))
        else:
            evidence.append(("prompt caching", "no cache_control on this call", "direct"))
        if system_chars:
            evidence.append(("fixed prompt", f"~{system_chars // 4:,} tokens of fixed text", "direct"
                             if isinstance(system_node, (ast.Constant, ast.JoinedStr)) else "resolved"))

        # images
        images = False
        for sub in ast.walk(node):
            if isinstance(sub, ast.Dict):
                for k, v in zip(sub.keys, sub.values):
                    if isinstance(k, ast.Constant) and k.value == "type" and isinstance(v, ast.Constant) \
                            and v.value in ("image", "image_url", "input_image"):
                        images = True
        resize_nearby = bool(func and re.search(r"thumbnail|\.resize\(|max_size", ast.get_source_segment(text, func) or ""))

        # loop invariance: does the request change from one iteration to the next?
        loop_vars = set()
        for loop in loops:
            target = getattr(loop, "target", None)
            if target is not None:
                loop_vars |= _names(target)
            for gen in getattr(loop, "generators", []):
                loop_vars |= _names(gen.target)
        used = _names(kw.get("messages")) | _names(kw.get("input")) | _names(kw.get("contents")) | _names(system_node)
        per_item = bool(loops) and not endless and bool(loop_vars & used)
        identical_in_loop = bool(loops) and not endless and bool(loop_vars) and not (loop_vars & used) and not spread

        # retries, logging, checkable output and hashing inside the enclosing function
        src = ast.get_source_segment(text, func) if func else text
        decorators = " ".join(ast.get_source_segment(text, d) or "" for d in (func.decorator_list if func else []))
        retry = bool(re.search(r"retry|backoff|tenacity", decorators + " " + (src or ""), re.I))
        capped = capped_loop or bool(re.search(r"stop_after_attempt|max_(?:tries|attempts|retries|rounds|iterations)|"
                                               r"range\(\d+\)|attempt\s*[<>]=?|retries\s*[<>]=?", src or ""))
        usage_logged = bool(re.search(r"\.usage\b|input_tokens|prompt_tokens", src or ""))
        checkable = bool(re.search(r"json\.loads|model_validate|parse_raw|response_format|input_schema|"
                                   r"jsonschema|pydantic|BaseModel", src or "")) or \
            bool(re.search(r"json|schema|fields", ast.get_source_segment(text, node) or "", re.I))
        hashed = bool(re.search(r"hashlib|sha256|md5|lru_cache|functools\.cache|@cache\b", (src or "") + decorators))
        simple = bool(SIMPLE_WORDS.search(func_name)) or bool(SIMPLE_WORDS.search(ast.get_source_segment(text, node) or ""))

        callers = []
        if wrapper and func:
            callers = [f"{func_name}()"]
        sites.append({
            "where": f"{relpath}:{node.lineno}", "provider": provider, "line": (ast.get_source_segment(text, node) or "")
            .splitlines()[0][:140], "function": func_name, "model": model, "model_level": model_level,
            "model_from_variable": model is None and model_level != "missing", "max_tokens": max_tokens,
            "system_tokens": (system_chars or 0) // 4, "changing_text_first": changing_first,
            "cache": cached, "cache_level": cache_level or ("file-clue" if file_has_cache else "direct"),
            "batch": provider.endswith("(batch)") or (file_has_batch and False),
            "in_loop": bool(loops) and not endless, "per_item": per_item, "identical_in_loop": identical_in_loop,
            "endless_loop": endless, "capped": capped, "retry": retry, "usage_logged": usage_logged,
            "checkable_output": checkable, "hash_cache": hashed, "simple_task": simple, "sends_images": images,
            "resizes_images": resize_nearby, "wrapper": wrapper, "spread_kwargs": spread,
            "evidence": evidence, "analysis": "python-ast",
        })

    # wrapper callers: where is the wrapping function itself called?
    for s in sites:
        if s["wrapper"] and s["function"] in functions:
            calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _attr_chain(n.func)[-1:] == [s["function"]]]
            s["wrapper_callers"] = [f"{relpath}:{c.lineno}" for c in calls]
    return sites
