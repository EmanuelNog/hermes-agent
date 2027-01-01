"""Fork split of upstream's test_compression_concurrent_fork.py into a package (file-size cap).

Upstream 953163d0e1 keeps only the ``_build_agent_with_db`` helper at the module path and
``tests/agent/test_idle_compaction_reference.py`` imports it from here — re-export it so the
upstream import resolves against the fork package.
"""

from ._helpers import _build_agent_with_db

__all__ = ["_build_agent_with_db"]
