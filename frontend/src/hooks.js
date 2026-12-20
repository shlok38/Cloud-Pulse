import { useCallback, useEffect, useState } from "react";

// Run an async loader and keep {data, error, loading}. Old data is kept when a refresh fails.
export function useLoader(loader, deps) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const load = useCallback(async () => {
    try {
      const data = await loader();
      setState({ data, error: null, loading: false });
    } catch (err) {
      setState((s) => ({ data: s.data, error: err.message, loading: false }));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return [state, load];
}

// Call every loader now and then every `ms` milliseconds while the component is mounted.
export function usePolling(loaders, ms) {
  useEffect(() => {
    const run = () => loaders.forEach((fn) => fn());
    run();
    const id = setInterval(run, ms);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...loaders, ms]);
}
