"""Install pages (DESIGN.md 26.9). These handlers only read: what can be installed how, the dry-run preview and the
copy-ready prompt. The install itself is the named action `install.form` in actions.py.

The browser sends a catalog id (from the URL), answers and channel ids. Never a path or a URL: where a playbook's
files are is decided on the server (`aipb.catalog.source_dir`)."""
from __future__ import annotations


def _refusal(e):
    from .app import HttpError
    return HttpError(404 if e.code == "not_found" else 400, e.code, None, e.extra)


def _answers(body: dict):
    """(answers, channels) of a preview or prompt request, with the same checks the action applies."""
    from .actions import ActionError, p_answers, p_ids
    from .app import HttpError
    if set(body) - {"answers", "channels"}:
        raise HttpError(400, "bad_params")
    try:
        return p_answers(body.get("answers", {})), p_ids(body.get("channels", []))
    except ActionError as e:
        raise HttpError(e.status, e.code)


def _run(fn):
    from aipb import installplan
    from aipb.util import AipbError
    from .app import HttpError
    try:
        return fn(installplan)
    except installplan.Refusal as e:
        raise _refusal(e)
    except AipbError as e:
        raise HttpError(400, "refused", None, {"detail": e.message})


def h_spec(c):
    return _run(lambda ip: ip.spec(c.panel.L, c.params["id"]))


def h_preview(c):
    answers, chosen = _answers(c.body)
    return _run(lambda ip: ip.plan(c.panel.L, c.params["id"], answers, chosen))


def h_prompt(c):
    answers, chosen = _answers(c.body)
    return _run(lambda ip: {"prompt": ip.prompt(c.panel.L, c.params["id"], answers, chosen)})


_ID = r"(?P<id>[a-z0-9][a-z0-9-]{1,40})"
ROUTES = [
    ("install.spec", "GET", r"/api/install/" + _ID, h_spec, "session"),
    ("install.preview", "POST", r"/api/install/" + _ID + "/preview", h_preview, "session"),
    ("install.prompt", "POST", r"/api/install/" + _ID + "/prompt", h_prompt, "session"),
]
