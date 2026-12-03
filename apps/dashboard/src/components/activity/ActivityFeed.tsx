import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { ActivityEvent, ActivityLevel } from '../../types/activity';
import { clock } from '../../utils/format';
import { EmptyState } from '../common/Layout';

export const MAX_ACTIVITY_CHARS = 200;

const LEVEL: Record<ActivityLevel, [string, string]> = {
  info: ['•', 'Info'],
  success: ['✓', 'Success'],
  warn: ['!', 'Warning'],
  error: ['✕', 'Error'],
};

function ActivityMessage({ message }: { message: string }) {
  const [expanded, setExpanded] = useState(false);
  if (message.length <= MAX_ACTIVITY_CHARS) {
    return <>{message}</>;
  }
  const visible = expanded ? message : `${message.slice(0, MAX_ACTIVITY_CHARS)}…`;
  return (
    <>
      {visible}{' '}
      <button
        type="button"
        className="btn-link"
        data-testid="activity-toggle"
        onClick={() => setExpanded((prev) => !prev)}
      >
        {expanded ? 'Show less' : 'Show more'}
      </button>
    </>
  );
}

export function ActivityFeed({ events, showTask = true }: { events: ActivityEvent[]; showTask?: boolean }) {
  if (!events.length) {return <EmptyState>No events recorded.</EmptyState>;}
  return (
    <ul className="feed" aria-live="off">
      {events.map((e) => {
        const [icon, label] = LEVEL[e.level];
        return (
          <li key={e.id} className={`feed-item feed-${e.level}`}>
            <time dateTime={e.timestamp} className="feed-time">{clock(e.timestamp, true)}</time>
            <span className="feed-level" title={label}><span aria-hidden="true">{icon}</span><span className="sr-only">{label}</span></span>
            <div>
              <div className="feed-source">{e.sourceLabel}</div>
              <div>
                <ActivityMessage message={e.message} />
                {showTask && e.taskId && <> · <Link to={`/tasks/${e.taskId}`}>{e.taskId}</Link></>}
              </div>
              {typeof e.metadata?.errorCode === 'string' && (
                <div className="feed-error-detail">
                  {e.metadata.errorCode}
                  {typeof e.metadata.errorMessage === 'string' && <> — {e.metadata.errorMessage}</>}
                </div>
              )}
              {e.metadata && Object.keys(e.metadata).length > 0 && (
                <details className="feed-details">
                  <summary>Details</summary>
                  <dl>
                    {Object.entries(e.metadata).map(([key, value]) => (
                      <div key={key}>
                        <dt>{key}</dt>
                        <dd>{String(value)}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
