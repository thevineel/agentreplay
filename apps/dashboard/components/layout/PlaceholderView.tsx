import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";

interface PlaceholderViewProps {
  title: string;
  description: string;
  badge: string;
  icon: ReactNode;
  codeHint?: string;
  ctaHref?: string;
  ctaLabel?: string;
}

export function PlaceholderView({
  title,
  description,
  badge,
  icon,
  codeHint,
  ctaHref = "/traces",
  ctaLabel = "Open Traces",
}: PlaceholderViewProps) {
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <Card>
        <CardHeader className="flex items-center justify-between gap-4">
          <div>
            <CardTitle>{title}</CardTitle>
            <CardDescription>{description}</CardDescription>
          </div>
          <span className="font-mono-tabular rounded border border-[#00D9FF]/35 bg-[#00D9FF]/10 px-2.5 py-0.5 text-[11px] font-medium text-[#00D9FF]">
            {badge}
          </span>
        </CardHeader>
        <CardContent className="p-0">
          <EmptyState
            icon={icon}
            title={`${title} workspace ready`}
            description={description}
            codeHint={codeHint}
            className="border-0 bg-transparent"
            action={
              <Link
                href={ctaHref}
                className="inline-flex items-center gap-2 rounded-md border border-[#00D9FF]/40 bg-[#00D9FF]/10 px-3.5 py-2 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/20"
              >
                <span>{ctaLabel}</span>
                <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
              </Link>
            }
          />
        </CardContent>
      </Card>
    </div>
  );
}
