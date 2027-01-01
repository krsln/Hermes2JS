import re

from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.core.Naming import to_js_identifier
from hermes_decompiler.pipeline.PipelineContext import PipelineContext
from hermes_decompiler.pipeline.PipelineStage import PipelineStage

logger = get_logger(__name__)

# `<LoadParam>: <Reg8: 6, UInt8: 2>`: the index counts `this` as 0.
_LOADED_PARAMETER = re.compile(r"<LoadParam(?:Long)?>: <Reg8: \d+, UInt(?:8|32): (\d+)>")


class SignatureStage(PipelineStage):
    """Derives the JS function name, params, and generator-ness from metadata."""

    def run(self, context: PipelineContext) -> PipelineContext:
        metadata = context.analysis.metadata

        function_name = metadata.get('function_name', f'func_{context.section_index}')

        # function_name comes straight from this function's own header
        # metadata and isn't guaranteed to be a valid JS identifier -
        # e.g. an anonymous generator/async body is named "?anon_0_..."
        # (see hermes_decompiler.core.Naming for why). This is what
        # CodeGenerationStage prints as the declared function's own
        # name, so it needs the same sanitizing every *reference* to
        # another function's name already gets (see CreateGenerator.py/
        # CreateGeneratorClosure.py/CreateClosure.py).
        context.function_name = to_js_identifier(function_name)

        # This only detects "is *some* flavor of generator", not "is async".
        #
        # Hermes lowers a plain `function*` generator and an `async function`
        # (or async generator) through the *identical* StartGenerator/
        # SaveGenerator/ResumeGenerator/CompleteGenerator suspend-resume
        # opcodes - there is no bytecode marker on this function's own
        # disassembly that tells the two apart. The real distinguishing
        # fact - whether the *caller* drives this closure directly (plain
        # generator) or hands it to Hermes's async-spawn machinery (async) -
        # lives in a different function's bytecode (whoever creates this
        # closure), which isn't available from a single section in
        # isolation.
        #
        # So we deliberately do NOT set an `is_async` flag here. Instead,
        # CodeGenerationStage derives async-ness after dispatch, from
        # whether any *real* AwaitExpression (a Call whose result feeds a
        # suspend point, as opposed to the unconditional placeholder every
        # resume point produces - see ResumeGenerator.py) survived in the
        # dispatched IR. That's still the same "Call directly before a
        # suspend" heuristic already used to decide "yield" vs "await" at
        # each individual suspend point (see GeneratorStateMachineRegionPass
        # and OpcodeDispatcher._handle_generator_await) - just applied once,
        # here, to the header keyword too, so the two stay consistent with
        # each other instead of the header unconditionally claiming "async".
        joined = '\n'.join(context.lines)
        context.is_generator = '<StartGenerator>' in joined

        context.header_kind = metadata.get('header_kind', 'normal')

        function_id = metadata.get('function_id', context.section_index)
        context.function_id = function_id
        context.creator_facts = (
            context.batch_tables.creator_table.facts_for(function_id) if context.batch_tables else None
        )

        if context.creator_facts is not None and context.creator_facts.is_generator:
            # The one signal that survives on hbc97+: nothing in this
            # function's own bytecode says so (see the docstring above and
            # CreatorTable's), but some other function's CreateGenerator
            # names this one as its target, which is true on every
            # version and is exactly what "is a generator body" means.
            context.is_generator = True

        if context.header_kind == 'generator':
            # This function's *own* header, independent of any batch
            # table: on hbc97+, an outer stub that only calls
            # CreateGenerator and returns still carries this - see
            # PipelineContext.header_kind. That stub's own bytecode has
            # no suspend/resume machinery either, exactly like the
            # CreateGenerator-target case above, so it gets the same
            # treatment for the same reason: printing it as `function*`
            # matches the keyword actually written in the source, even
            # though the body shown here is just the factory call - the
            # real `yield`s live in the separate CreateGenerator target.
            # This is also what covers a standalone section processed
            # without a creator_table at all, where this function's own
            # header is the only signal available.
            context.is_generator = True

        context.params = self._parameters(context, joined)

        return context

    @staticmethod
    def _parameters(context: PipelineContext, joined: str) -> list[str]:
        """`param1`..`paramN`, up to the highest one the header counts or the body loads.

        The header counts `this` and the parameters up to the first default or rest one (the `length` of the
        function); the body loads those behind it all the same (F-413). Not so in a lowered generator body (hbc97+,
        no `StartGenerator`): what it loads beyond the header is the resume protocol's value and action, which the
        fold into `yield` consumes.
        """
        param_count = context.analysis.metadata.get('param_count', 0)
        facts = context.creator_facts
        lowered_generator_body = facts is not None and facts.is_generator and '<StartGenerator>' not in joined

        if not lowered_generator_body:
            loaded = max(map(int, _LOADED_PARAMETER.findall(joined)), default=0)
            param_count = max(param_count, loaded + 1)

        return [f"param{i}" for i in range(1, param_count)]
