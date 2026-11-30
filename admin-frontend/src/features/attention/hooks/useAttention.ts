import { createContext, useContext } from "react";
import type { AttentionItem, AttentionTarget } from "../types";
import type { TowerView } from "../components/ActionTowerTabs";

export interface AttentionContextValue {
  onTowerView: (view: TowerView) => void;
  items: AttentionItem[];
  unreadCount: number;
  onTarget: (target: AttentionTarget) => void;
  actionError?: string;
  loading: boolean;
  error: boolean;
  selectedId: string | null;
  expanded: string[];
  onExpanded: (id: string, open: boolean) => void;
  onSelect: (item: AttentionItem) => void;
  onRetry: () => void;
}

export const AttentionContext = createContext<AttentionContextValue | null>(
  null,
);
export function useAttention() {
  const value = useContext(AttentionContext);
  if (!value) throw new Error("AttentionProvider is required");
  return value;
}
