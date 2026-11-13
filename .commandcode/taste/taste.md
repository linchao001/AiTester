# Taste

## Code & Design Preferences

- Rejects word/size caps in extraction pipelines: prefers "extract everything and give it all" over budget-based truncation, with whatever is pruned explained in a coverage/ledger line rather than silently clipped. Confidence: 0.55
- Skeptical of extra abstraction layers and parallel structures: when a capability already lives in the adapter/tool layer, expects the owning subgraph to invoke that tool directly rather than adding a separate helper module; challenges new modules/directories with "does this need to exist?" and "is this a duplicate that can be deleted?". Confidence: 0.55
