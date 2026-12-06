"""Moved to `hermes_decompiler.ir.memory` (F-382); kept so the old path still imports."""
from hermes_decompiler.ir.memory import property_key, stored_member, read_members, may_alias

__all__ = ['property_key', 'stored_member', 'read_members', 'may_alias']
