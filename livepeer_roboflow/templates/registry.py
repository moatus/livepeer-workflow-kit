"""Graph templates — scaffolds that materialize into ordinary Roboflow workflow JSON.

A :class:`GraphTemplate` is a *scaffold* (per the spec "Graph Templates"): it expands into a
deterministic, ordered list of normal Roboflow step dicts plus a *source map* that records,
for every generated step id, which template/version/role produced it. Templates never hide
implementation forever — the expanded graph is debuggable and ejectable.

One active portable template ships today:

* ``screen_understanding_path`` v2.0.0
  ``WorkflowImage -> livepeer_image_screen_understanding``

The former ``stream_transcription_path`` constant remains importable only for
legacy compatibility. It is deliberately absent from :data:`TEMPLATES` because
Roboflow has no audio input kind; audio capture and transcription orchestration
belong to the supervised session runtime.

Expansion is **deterministic**: step ids are derived from ``prefix`` + the step's ordinal
index, with no randomness, time, or hashing. Re-running ``materialize`` with the same
arguments yields byte-identical output.

A Roboflow step dict has the shape::

    {"type": "roboflow_livepeer_blocks/<name>@v1", "name": "<step_id>", ...inputs...}

Wiring between steps uses ``"$steps.<prev_step_id>.<field>"`` selector strings. The first
step of a template wires its primary input from a caller-supplied selector (e.g. a source
block output or a workflow input), looked up in the ``inputs`` mapping by *role*.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

# Roboflow plugin namespace; block ``type`` strings look like
# ``roboflow_livepeer_blocks/<name>@v1``.
PLUGIN_NAMESPACE = "roboflow_livepeer_blocks"

# A source-map entry: generated step id -> {template, template_version, role}.
SourceMap = Dict[str, Dict[str, str]]
# The output of materialization: ordered step dicts + the source map.
Materialized = Tuple[List[Dict[str, Any]], SourceMap]


def _step_type(block_name: str) -> str:
    """Return the fully-qualified Roboflow step ``type`` for a plugin block name."""

    return f"{PLUGIN_NAMESPACE}/{block_name}@v1"


def _selector(step_id: str, field_name: str) -> str:
    """Return a Roboflow ``$steps.<step>.<field>`` selector string."""

    return f"$steps.{step_id}.{field_name}"


@dataclass(frozen=True)
class TemplateStep:
    """A single step contract inside a :class:`GraphTemplate`.

    ``role`` is a stable, human-meaningful identifier for the step within the template
    (recorded in the source map). ``block_name`` is the plugin block (without namespace or
    ``@v1``). ``primary_input`` is the manifest field the step's main upstream descriptor
    wires into. ``primary_output`` is the manifest field downstream steps read. ``extra``
    are static/selector inputs templated with ``params``/``inputs`` at materialization time.
    """

    role: str
    block_name: str
    primary_input: str
    primary_output: str
    extra: Tuple[Tuple[str, str], ...] = ()


# A factory builds the static (non-wiring) inputs for a step from resolved params/inputs.
StepFactory = Callable[
    ["GraphTemplate", int, Mapping[str, Any], Mapping[str, Any]], Dict[str, Any]
]


@dataclass(frozen=True)
class GraphTemplate:
    """A named, semver-pinned scaffold that expands into Roboflow step dicts.

    Parameters
    ----------
    name:
        Stable template identifier (e.g. ``stream_transcription_path``).
    version:
        Semver string (e.g. ``1.0.0``).
    params:
        Declared parameters with their defaults. ``materialize`` merges caller-supplied
        ``params`` over these defaults so expansion is total and deterministic.
    steps:
        Ordered list of :class:`TemplateStep`. The first step's primary input is wired from
        the caller-supplied ``inputs`` mapping (keyed by ``input_role``); subsequent steps
        wire from the previous step's ``primary_output``.
    input_role:
        The key looked up in the ``inputs`` mapping to source the first step's primary input
        selector. Defaults to ``"source"``.
    step_factory:
        Optional override that builds a step's static inputs. When ``None``, the default
        factory applies each step's declared ``extra`` entries, resolving ``$param:<name>``
        and ``$input:<name>`` placeholders against the merged params/inputs.
    """

    name: str
    version: str
    steps: Tuple[TemplateStep, ...]
    params: Dict[str, Any] = field(default_factory=dict)
    input_role: str = "source"
    step_factory: Optional[StepFactory] = None

    # -- helpers ---------------------------------------------------------------------

    def step_id(self, prefix: str, index: int) -> str:
        """Return the deterministic step id for the step at ``index`` under ``prefix``.

        Ids are ``<prefix>_<NN>_<role>`` (zero-padded ordinal) so they sort by position and
        stay readable. No randomness or time is involved.
        """

        role = self.steps[index].role
        return f"{prefix}_{index:02d}_{role}"

    def resolve_params(self, params: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        """Merge caller ``params`` over the template defaults (caller wins)."""

        merged: Dict[str, Any] = dict(self.params)
        if params:
            for key, value in params.items():
                merged[key] = value
        return merged

    def _default_extra(
        self,
        index: int,
        merged_params: Mapping[str, Any],
        inputs: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Resolve a step's declared ``extra`` inputs against params/inputs.

        Values support two placeholder forms: ``$param:<name>`` resolves to a merged param,
        ``$input:<name>`` resolves to an entry in the caller ``inputs`` mapping. Any other
        value is passed through verbatim (literals or pre-built selector strings).
        """

        resolved: Dict[str, Any] = {}
        for key, raw in self.steps[index].extra:
            if isinstance(raw, str) and raw.startswith("$param:"):
                pname = raw[len("$param:") :]
                if pname in merged_params:
                    resolved[key] = merged_params[pname]
            elif isinstance(raw, str) and raw.startswith("$input:"):
                iname = raw[len("$input:") :]
                if iname in inputs:
                    resolved[key] = inputs[iname]
            else:
                resolved[key] = raw
        return resolved

    # -- expansion -------------------------------------------------------------------

    def materialize(
        self,
        prefix: str,
        inputs: Optional[Mapping[str, Any]] = None,
        params: Optional[Mapping[str, Any]] = None,
    ) -> Materialized:
        """Expand the template into ``(step_dicts, source_map)``.

        Parameters
        ----------
        prefix:
            Deterministic id prefix; combined with each step's ordinal index to form ids.
        inputs:
            Upstream wiring. The first step's ``primary_input`` is wired to
            ``inputs[input_role]`` (a selector string such as
            ``"$steps.media_source.source_descriptor"`` or ``"$inputs.source"``). Additional
            entries are available to ``$input:<name>`` placeholders.
        params:
            Caller parameter overrides merged over the template defaults.

        Returns
        -------
        A tuple ``(steps, source_map)`` where ``steps`` is the ordered list of Roboflow step
        dicts and ``source_map`` maps each generated step id to
        ``{"template", "template_version", "role"}``.
        """

        inputs = dict(inputs or {})
        merged_params = self.resolve_params(params)

        steps: List[Dict[str, Any]] = []
        source_map: SourceMap = {}
        prev_id: Optional[str] = None
        prev_output: Optional[str] = None

        for index, tstep in enumerate(self.steps):
            sid = self.step_id(prefix, index)

            # Resolve the primary upstream input selector.
            if index == 0:
                primary_selector = inputs.get(self.input_role)
            else:
                assert prev_id is not None and prev_output is not None
                primary_selector = _selector(prev_id, prev_output)

            step: Dict[str, Any] = {
                "type": _step_type(tstep.block_name),
                "name": sid,
            }
            if primary_selector is not None:
                step[tstep.primary_input] = primary_selector

            # Static / templated extra inputs.
            if self.step_factory is not None:
                extra = self.step_factory(self, index, merged_params, inputs)
            else:
                extra = self._default_extra(index, merged_params, inputs)
            for key, value in extra.items():
                # Never let an extra input clobber wiring keys silently.
                if key not in step:
                    step[key] = value

            steps.append(step)
            source_map[sid] = {
                "template": self.name,
                "template_version": self.version,
                "role": tstep.role,
            }

            prev_id = sid
            prev_output = tstep.primary_output

        return steps, source_map

    def step_types(self) -> List[str]:
        """Return the ordered list of fully-qualified step types this template emits."""

        return [_step_type(s.block_name) for s in self.steps]


# ---------------------------------------------------------------------------------------
# Template definitions
# ---------------------------------------------------------------------------------------

STREAM_TRANSCRIPTION_PATH = GraphTemplate(
    name="stream_transcription_path",
    version="1.0.0",
    input_role="source",
    params={
        "duration_seconds": 60,
    },
    steps=(
        TemplateStep(
            role="pcm16",
            block_name="livepeer_pcm16_audio_transform",
            primary_input="source_descriptor",
            primary_output="pcm_descriptor",
        ),
        TemplateStep(
            role="stream_transcription",
            block_name="livepeer_stream_transcription",
            primary_input="pcm_descriptor",
            primary_output="transcription_session",
            extra=(("duration_seconds", "$param:duration_seconds"),),
        ),
        TemplateStep(
            role="transcript_events",
            block_name="livepeer_transcript_events",
            primary_input="transcription_session",
            primary_output="events",
        ),
    ),
)


SCREEN_UNDERSTANDING_PATH = GraphTemplate(
    name="screen_understanding_path",
    version="2.0.0",
    input_role="image",
    params={
        "analysis_mode": "image_understanding",
        "max_total_units": 1,
    },
    steps=(
        TemplateStep(
            role="screen_understanding",
            block_name="livepeer_image_screen_understanding",
            primary_input="image",
            primary_output="result",
            extra=(
                ("analysis_mode", "$param:analysis_mode"),
                ("max_total_units", "$param:max_total_units"),
                ("provider", "$input:provider"),
                ("session_id", "$input:session_id"),
                ("output_dir", "$input:output_dir"),
            ),
        ),
    ),
)


#: Registry of available graph templates, keyed by template name.
TEMPLATES: Dict[str, GraphTemplate] = {
    SCREEN_UNDERSTANDING_PATH.name: SCREEN_UNDERSTANDING_PATH,
}


def get_template(name: str) -> GraphTemplate:
    """Return the registered template named ``name`` or raise ``KeyError``."""

    if name not in TEMPLATES:
        available = ", ".join(sorted(TEMPLATES)) or "(none)"
        raise KeyError(f"unknown graph template {name!r}; available: {available}")
    return TEMPLATES[name]


def expand_template(
    name: str,
    prefix: str,
    inputs: Optional[Mapping[str, Any]] = None,
    params: Optional[Mapping[str, Any]] = None,
) -> Materialized:
    """Look up ``name`` and materialize it. Convenience wrapper over ``GraphTemplate``.

    Returns ``(step_dicts, source_map)``; raises ``KeyError`` for an unknown template.
    """

    return get_template(name).materialize(prefix, inputs=inputs, params=params)


__all__ = [
    "PLUGIN_NAMESPACE",
    "SourceMap",
    "Materialized",
    "TemplateStep",
    "StepFactory",
    "GraphTemplate",
    "STREAM_TRANSCRIPTION_PATH",
    "SCREEN_UNDERSTANDING_PATH",
    "TEMPLATES",
    "get_template",
    "expand_template",
]
