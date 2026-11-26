/**
 * Runs `task` right after the current effect finishes (in a microtask) instead of
 * synchronously inside it, so data loaders that set state don't trigger cascading
 * renders during the effect (react-hooks/set-state-in-effect). Returns a cleanup that
 * cancels the task if the component unmounts or the effect re-runs first.
 *
 * Usage: useEffect(() => runAfterEffect(loadData), [dep]);
 */
export function runAfterEffect(task: () => unknown): () => void {
  let active = true;
  queueMicrotask(() => {
    if (active) void task();
  });
  return () => {
    active = false;
  };
}
