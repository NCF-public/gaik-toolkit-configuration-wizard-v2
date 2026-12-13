"use client";

import dynamic from "next/dynamic";

const BpmnViewer = dynamic(() => import("@/components/bpmn-viewer").then((m) => m.BpmnViewer), { ssr: false });

/** The process diagram to look at: no editing, no controls. */
export function ReviewDiagram({ xml, label, failed }: { xml: string; label: string; failed: string }) {
  return (
    <div className="mt-2 h-[26rem] rounded-md border border-border">
      <BpmnViewer xml={xml} ariaLabel={label} loadErrorLabel={failed} rendererMode="gaik" />
    </div>
  );
}
