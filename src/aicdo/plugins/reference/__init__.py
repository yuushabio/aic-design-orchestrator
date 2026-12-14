"""Reference algorithms: ordinary plugins that ship with aicdo as worked examples.

`rows` / `anneal` (placers), `maze` (router) and `pairs` (constraint finder) use exactly the
API a user's plugin uses and are registered through the same entry-point groups. They do not
import any backend. Copy one as the start of your own (`aicdo plugin new`).
"""

#: Picker group of the reference plugins.
REFERENCE_GROUP = "Reference (AICDO)"
#: Provider of the reference plugins (the Backend select of Placing / Routing).
REFERENCE_PROVIDER = "aicdo"
