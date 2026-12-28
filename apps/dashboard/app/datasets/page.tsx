import { Database } from "lucide-react";
import { PlaceholderView } from "@/components/layout/PlaceholderView";

export default function DatasetsPage() {
  return (
    <PlaceholderView
      title="Datasets"
      description="Promote recorded production traces into versioned golden test cases with deterministic tool fixtures."
      badge="PHASE 6"
      icon={<Database className="h-5 w-5" aria-hidden="true" />}
    />
  );
}
