import { useEffect, useRef } from 'react';
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog';

export type Confirmation = {
  title: string;
  description: string;
  actionLabel: string;
  onConfirm: () => void;
  returnFocus: HTMLElement | null;
};

export function ConfirmationDialog({ confirmation, onClose }: {
  confirmation: Confirmation | null;
  onClose: () => void;
}) {
  const returnFocus = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (confirmation) returnFocus.current = confirmation.returnFocus;
  }, [confirmation]);
  return <AlertDialog open={confirmation !== null} onOpenChange={open => { if (!open) onClose(); }}>
    <AlertDialogContent
      onCloseAutoFocus={event => { event.preventDefault(); returnFocus.current?.focus(); }}>
      <AlertDialogHeader>
        <AlertDialogTitle>{confirmation?.title}</AlertDialogTitle>
        <AlertDialogDescription>{confirmation?.description}</AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <AlertDialogCancel>Cancel</AlertDialogCancel>
        <AlertDialogAction variant="destructive" onClick={() => confirmation?.onConfirm()}>
          {confirmation?.actionLabel}
        </AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>;
}
