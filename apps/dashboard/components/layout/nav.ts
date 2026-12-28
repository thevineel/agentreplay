import {
  Activity,
  BarChart3,
  Database,
  FlaskConical,
  GitCompare,
  LayoutDashboard,
  Play,
  Settings,
  type LucideIcon,
} from "lucide-react";

export interface NavRouteItem {
  href: string;
  label: string;
  description: string;
  icon: LucideIcon;
  shortcut: string;
}

export const NAV_ITEMS: readonly NavRouteItem[] = [
  {
    href: "/",
    label: "Overview",
    description: "System health and activity",
    icon: LayoutDashboard,
    shortcut: "G O",
  },
  {
    href: "/traces",
    label: "Traces",
    description: "Execution history",
    icon: Activity,
    shortcut: "G T",
  },
  {
    href: "/replay",
    label: "Replay Studio",
    description: "Reproduce and inspect failures",
    icon: Play,
    shortcut: "G R",
  },
  {
    href: "/comparisons",
    label: "Comparisons",
    description: "Compare execution runs",
    icon: GitCompare,
    shortcut: "G C",
  },
  {
    href: "/evaluations",
    label: "Evaluations",
    description: "Datasets and experiments",
    icon: FlaskConical,
    shortcut: "G E",
  },
  {
    href: "/datasets",
    label: "Datasets",
    description: "Reusable test cases",
    icon: Database,
    shortcut: "G D",
  },
  {
    href: "/analytics",
    label: "Analytics",
    description: "Latency, errors and token usage",
    icon: BarChart3,
    shortcut: "G A",
  },
  {
    href: "/settings",
    label: "Settings",
    description: "Projects, keys and retention",
    icon: Settings,
    shortcut: "G S",
  },
] as const;

export function isRouteActive(pathname: string, href: string): boolean {
  if (href === "/") {
    return pathname === "/";
  }
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function findRouteMeta(pathname: string): NavRouteItem {
  const matched = NAV_ITEMS.find((item) => isRouteActive(pathname, item.href));
  return matched ?? NAV_ITEMS[0]!;
}
