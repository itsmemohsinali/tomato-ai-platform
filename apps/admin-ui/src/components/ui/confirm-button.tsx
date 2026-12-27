"use client";

import { useId, useRef, type ReactNode } from "react";

import { Button } from "./button";

/** A button for a destructive action: asks first, then calls `onConfirm`. */
export function ConfirmButton({
  label,
  title,
  confirmLabel,
  onConfirm,
  children,
}: {
  label: string;
  title: string;
  confirmLabel: string;
  onConfirm: () => void;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  function confirm() {
    dialog.current?.close();
    onConfirm();
  }

  return (
    <>
      <Button variant="dangerQuiet" onClick={() => dialog.current?.showModal()}>
        {label}
      </Button>
      <dialog
        ref={dialog}
        aria-labelledby={titleId}
        className="m-auto w-[calc(100%-1.5rem)] max-w-[440px] rounded-md border border-line bg-surface p-4 text-left whitespace-normal text-ink shadow-menu backdrop:bg-ink/30"
      >
        <h2 id={titleId} className="text-base font-medium break-words">
          {title}
        </h2>
        <p className="mt-1 text-sm text-ink-muted">{children}</p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => dialog.current?.close()}>
            Cancel
          </Button>
          <Button variant="danger" onClick={confirm}>
            {confirmLabel}
          </Button>
        </div>
      </dialog>
    </>
  );
}
