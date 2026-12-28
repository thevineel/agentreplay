import type { HTMLAttributes, ReactNode } from "react";

interface CardProps extends HTMLAttributes<HTMLDivElement> {
  children: ReactNode;
  variant?: "default" | "error" | "interactive";
  className?: string;
}

export function Card({
  children,
  variant = "default",
  className = "",
  ...props
}: CardProps) {
  const variantClasses =
    variant === "error"
      ? "border-[#EF4444]/40 bg-[#2A1218]"
      : variant === "interactive"
        ? "border-[#243047] bg-[#161F30] transition-colors hover:border-[#00D9FF]/40 hover:bg-[#1C273D]"
        : "border-[#243047] bg-[#161F30]";

  return (
    <div {...props} className={`rounded-lg border ${variantClasses} ${className}`}>
      {children}
    </div>
  );
}

interface CardHeaderProps {
  children: ReactNode;
  className?: string;
}

export function CardHeader({ children, className = "" }: CardHeaderProps) {
  return (
    <div className={`border-b border-[#243047]/80 px-4 py-3 ${className}`}>
      {children}
    </div>
  );
}

export function CardTitle({ children, className = "" }: CardHeaderProps) {
  return (
    <h2 className={`text-sm font-semibold tracking-tight text-[#F1F5F9] ${className}`}>
      {children}
    </h2>
  );
}

export function CardDescription({ children, className = "" }: CardHeaderProps) {
  return <p className={`mt-0.5 text-xs text-[#94A3B8] ${className}`}>{children}</p>;
}

export function CardContent({ children, className = "" }: CardHeaderProps) {
  return <div className={`p-4 ${className}`}>{children}</div>;
}
