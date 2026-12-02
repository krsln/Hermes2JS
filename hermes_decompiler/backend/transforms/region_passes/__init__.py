"""Public entry points for the region-pass pipeline stage."""

from ._base import RegionPass
from .BooleanChainRegionPass import BooleanChainRegionPass
from .ConditionalExpressionRegionPass import ConditionalExpressionRegionPass
from .ConstantConditionRegionPass import ConstantConditionRegionPass
from .DeadMovEliminationPass import DeadMovEliminationPass
from .DeadThisPlaceholderPass import DeadThisPlaceholderPass
from .DeadUndefinedStorePass import DeadUndefinedStorePass, FlowSnapshot
from .EmptyIfArmRegionPass import EmptyIfArmRegionPass
from .ForEachRegionPass import ForEachRegionPass
from .FreshValueCopyFoldPass import FreshValueCopyFoldPass
from .GuardExitRegionPass import GuardExitRegionPass
from .GuardIntoConditionRegionPass import GuardIntoConditionRegionPass
from .GeneratorStateMachineRegionPass import GeneratorStateMachineRegionPass
from .ResumedReturnCollapseRegionPass import ResumedReturnCollapseRegionPass
from .IfTailMergeRegionPass import IfTailMergeRegionPass
from .InductionVariableNamingPass import InductionVariableNamingPass
from .LoopConditionRegionPass import LoopConditionRegionPass
from .LoopGuardInitializerPass import LoopGuardInitializerPass
from .LoopInductionAliasPass import LoopInductionAliasPass
from .LoopContinueRegionPass import LoopContinueRegionPass
from .NullishAssignmentRegionPass import NullishAssignmentRegionPass
from .RedundantJumpRegionPass import RedundantJumpRegionPass
from .ReturnValueResolutionPass import ReturnValueResolutionPass
from .TrailingReturnRegionPass import TrailingReturnRegionPass
from .ConditionalContinueRegionPass import ConditionalContinueRegionPass
from .LoopExitBreakRegionPass import LoopExitBreakRegionPass
from .UnfoldedMergeRepairPass import UnfoldedMergeRepairPass
from .LoopCarriedDefinitionPass import LoopCarriedDefinitionPass
from .NestedIfMergeRegionPass import NestedIfMergeRegionPass

__all__ = [
    "RegionPass",
    "BooleanChainRegionPass",
    "ConditionalExpressionRegionPass",
    "ConstantConditionRegionPass",
    "DeadMovEliminationPass",
    "DeadThisPlaceholderPass",
    "EmptyIfArmRegionPass",
    "DeadUndefinedStorePass", "FlowSnapshot",
    "ForEachRegionPass",
    "FreshValueCopyFoldPass",
    "GuardExitRegionPass",
    "GuardIntoConditionRegionPass",
    "GeneratorStateMachineRegionPass",
    "ResumedReturnCollapseRegionPass",
    "IfTailMergeRegionPass",
    "InductionVariableNamingPass",
    "LoopConditionRegionPass",
    "LoopGuardInitializerPass",
    "LoopInductionAliasPass",
    "LoopContinueRegionPass",
    "NestedIfMergeRegionPass",
    "NullishAssignmentRegionPass",
    "RedundantJumpRegionPass",
    "ReturnValueResolutionPass",
    "TrailingReturnRegionPass",
    "ConditionalContinueRegionPass",
    "LoopExitBreakRegionPass",
    "UnfoldedMergeRepairPass",
    "LoopCarriedDefinitionPass",
]
