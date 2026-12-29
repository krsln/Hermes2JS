"""Public entry points for the region-pass pipeline stage."""

from ._base import RegionPass
from .BooleanChainRegionPass import BooleanChainRegionPass
from .ConditionalExpressionRegionPass import ConditionalExpressionRegionPass
from .ConstantConditionRegionPass import ConstantConditionRegionPass
from .DeadMovEliminationPass import DeadMovEliminationPass
from .DeadThisPlaceholderPass import DeadThisPlaceholderPass
from .DeadPureStorePass import DeadPureStorePass
from .DeadUndefinedStorePass import DeadUndefinedStorePass, FlowSnapshot
from .EmptyIfArmRegionPass import EmptyIfArmRegionPass
from .ForEachRegionPass import ForEachRegionPass
from .FreshValueCopyFoldPass import FreshValueCopyFoldPass
from .GuardExitRegionPass import GuardExitRegionPass
from .GeneratorStateMachineRegionPass import GeneratorStateMachineRegionPass
from .ResumedReturnCollapseRegionPass import ResumedReturnCollapseRegionPass
from .IfTailMergeRegionPass import IfTailMergeRegionPass
from .InductionVariableNamingPass import InductionVariableNamingPass
from .LoopConditionRegionPass import LoopConditionRegionPass
from .LoopGuardInitializerPass import LoopGuardInitializerPass
from .LoopInductionAliasPass import LoopInductionAliasPass
from .LoopContinueRegionPass import LoopContinueRegionPass
from .LoopUpdateFoldPass import LoopUpdateFoldPass
from .NullishAssignmentRegionPass import NullishAssignmentRegionPass
from .RedundantJumpRegionPass import RedundantJumpRegionPass
from .SwitchLoopBreakRegionPass import SwitchLoopBreakRegionPass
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
    "DeadPureStorePass", "DeadUndefinedStorePass", "FlowSnapshot",
    "ForEachRegionPass",
    "FreshValueCopyFoldPass",
    "GuardExitRegionPass",
    "GeneratorStateMachineRegionPass",
    "ResumedReturnCollapseRegionPass",
    "IfTailMergeRegionPass",
    "InductionVariableNamingPass",
    "LoopConditionRegionPass",
    "LoopGuardInitializerPass",
    "LoopUpdateFoldPass",
    "LoopInductionAliasPass",
    "LoopContinueRegionPass",
    "NestedIfMergeRegionPass",
    "NullishAssignmentRegionPass",
    "RedundantJumpRegionPass",
    "SwitchLoopBreakRegionPass",
    "ReturnValueResolutionPass",
    "TrailingReturnRegionPass",
    "ConditionalContinueRegionPass",
    "LoopExitBreakRegionPass",
    "UnfoldedMergeRepairPass",
    "LoopCarriedDefinitionPass",
]
