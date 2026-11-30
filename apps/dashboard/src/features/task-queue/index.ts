import { useEffect } from 'react';
import { useAsync } from '../../hooks/useAsync';
import { getQueue } from '../../services/tasks/taskService';

/** How often the tasks page re-reads the queue while it is open. */
const POLL_MS = 5000;

/** The admission queue: what is driving and what waits for a slot. */
export function useTaskQueue() {
  const queue = useAsync(getQueue);
  const reload = queue.reload;
  useEffect(() => {
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [reload]);
  return queue;
}
