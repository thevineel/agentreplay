import type { ReactNode } from "react";
import { Card, CardContent } from "@/components/ui/Card";

interface EmptyStateProps {
  icon: ReactNode;
  title: string;
  description: string;
  codeHint?: string;
  action?: ReactNode;
  className?: string;
}

export function EmptyState({
  icon,
  title,
  description,
  codeHint,
  action,
  className = "",
}: EmptyStateProps) {
  return (
    <Card className={className}>
      <CardContent className="flex flex-col items-center justify-center px-6 py-12 text-center">
        <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-lg border border-[#243047] bg-[#0B0F17] text-[#00D9FF]">
          {icon}
        </div>
        <h3 className="text-sm font-semibold text-[#F1F5F9]">{title}</h3>
        <p className="mt-1.5 max-w-md text-xs leading-relaxed text-[#94A3B8]">
          {description}
        </p>
        {codeHint ? (
          <pre className="font-mono-tabular mt-4 max-w-full overflow-x-auto rounded border border-[#243047] bg-[#0B0F17] px-3 py-2 text-left text-[11px] text-[#CBD5E1]">
            <code>{codeHint}</code>
          </pre>
        ) : null}
        {action ? <div className="mt-4">{action}</div> : null}
      </CardContent>
    </Card>
  );
}
