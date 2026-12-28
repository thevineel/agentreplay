import { Play } from "lucide-react";
import { PlaceholderView } from "@/components/layout/PlaceholderView";

export default function ReplayPage() {
  return (
    <PlaceholderView
      title="Replay Studio"
      description="Reproduce production agent failures deterministically in Mode A (Recorded), Mode B (Hybrid), or capped Mode C (Live)."
      badge="PHASE 5"
      icon={<Play className="h-5 w-5" aria-hidden="true" />}
      codeHint={'{ "schema_version": "1.0", "mode": "recorded", "safety_policy": { "allow_live_side_effects": false } }'}
    />
  );
}
