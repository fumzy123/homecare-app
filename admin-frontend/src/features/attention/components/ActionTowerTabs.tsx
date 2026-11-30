import { useRef } from "react";

export type TowerView = "work" | "updates" | "ask";

// Layer 2: controlled tabs shared by the embedded, floating and docked tower.
export function ActionTowerTabs({
  view,
  onChange,
  id,
  actions = 0,
  unreadCount = 0,
  includeAsk = true,
}: {
  view: TowerView;
  onChange: (view: TowerView) => void;
  id: string;
  actions?: number;
  unreadCount?: number;
  includeAsk?: boolean;
}) {
  const tabs = useRef<Array<HTMLButtonElement | null>>([]);
  const views: TowerView[] = includeAsk
    ? ["work", "updates", "ask"]
    : ["work", "updates"];
  return (
    <div className="tower-tabs" role="tablist" aria-label="Action Tower views">
      {views.map((key, index) => (
        <button
          key={key}
          ref={(element) => {
            tabs.current[index] = element;
          }}
          type="button"
          role="tab"
          id={`${id}-tab-${key}`}
          aria-selected={view === key}
          aria-controls={`${id}-content`}
          tabIndex={view === key ? 0 : -1}
          onClick={() => onChange(key)}
          onKeyDown={(event) => {
            let next: number;
            if (event.key === "ArrowRight") next = (index + 1) % views.length;
            else if (event.key === "ArrowLeft")
              next = (index + views.length - 1) % views.length;
            else if (event.key === "Home") next = 0;
            else if (event.key === "End") next = views.length - 1;
            else return;
            event.preventDefault();
            tabs.current[next]?.focus();
            onChange(views[next]);
          }}
        >
          {key === "work" ? (
            <>
              Your Work <span>{actions}</span>
            </>
          ) : key === "updates" ? (
            <>
              Recent Activity{" "}
              {unreadCount > 0 && (
                <span className="tower-unread-count">{unreadCount}</span>
              )}
            </>
          ) : (
            "Ask Care Harbor"
          )}
        </button>
      ))}
    </div>
  );
}
