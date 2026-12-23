import type React from "react";

export default function PageContainer({
  title,
  children,
  headingRef,
}: {
  title: string;
  children: React.ReactNode;
  /** For moving focus to the heading when the control that had it is gone. */
  headingRef?: React.Ref<HTMLHeadingElement>;
}) {
  return (
    <>
      <h2
        ref={headingRef}
        tabIndex={headingRef ? -1 : undefined}
        className="shrink-0 text-xl font-semibold mb-3 focus:outline-none"
      >
        {title}
      </h2>

      <>{children}</>
    </>
  );
}
