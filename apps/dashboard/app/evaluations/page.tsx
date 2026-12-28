import { FlaskConical } from "lucide-react";
import { PlaceholderView } from "@/components/layout/PlaceholderView";

export default function EvaluationsPage() {
  return (
    <PlaceholderView
      title="Evaluations"
      description="Run deterministic and LLM-judge scoring experiments against immutable dataset versions."
      badge="PHASE 6"
      icon={<FlaskConical className="h-5 w-5" aria-hidden="true" />}
    />
  );
}
