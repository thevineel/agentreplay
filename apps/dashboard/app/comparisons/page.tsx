import { GitCompare } from "lucide-react";
import { PlaceholderView } from "@/components/layout/PlaceholderView";

export default function ComparisonsPage() {
  return (
    <PlaceholderView
      title="Comparisons"
      description="Side-by-side span tree, prompt, tool call, token, and latency diffs across baseline and replayed traces."
      badge="PHASE 5"
      icon={<GitCompare className="h-5 w-5" aria-hidden="true" />}
    />
  );
}
