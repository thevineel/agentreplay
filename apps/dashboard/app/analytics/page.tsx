import { BarChart3 } from "lucide-react";
import { PlaceholderView } from "@/components/layout/PlaceholderView";

export default function AnalyticsPage() {
  return (
    <PlaceholderView
      title="Analytics"
      description="Track P50/P95 span latency, error rates, token consumption, and estimated USD cost across models."
      badge="PHASE 6"
      icon={<BarChart3 className="h-5 w-5" aria-hidden="true" />}
    />
  );
}
