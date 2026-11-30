/**
 * Form building blocks (no UI library). A field wires its label, description, counter and error
 * to the control with `aria-describedby` and `aria-invalid` (WAI-ARIA APG: forms practices).
 */

export const CONTROL_CLASS =
  "block w-full rounded-md border border-field bg-background px-3 py-2 text-foreground aria-[invalid=true]:border-danger aria-[invalid=true]:border-2";

export interface ControlProps {
  id: string;
  "aria-describedby": string | undefined;
  "aria-invalid": true | undefined;
}

function joinIds(ids: readonly (string | false | undefined)[]): string | undefined {
  const present = ids.filter((id): id is string => typeof id === "string" && id.length > 0);
  return present.length > 0 ? present.join(" ") : undefined;
}

export function Field({
  id,
  label,
  description,
  counter,
  error,
  children,
}: Readonly<{
  id: string;
  label: string;
  description?: React.ReactNode;
  counter?: React.ReactNode;
  error?: string;
  children: (props: ControlProps) => React.ReactNode;
}>) {
  const props: ControlProps = {
    id,
    "aria-describedby": joinIds([
      description ? `${id}-desc` : undefined,
      counter ? `${id}-count` : undefined,
      error ? `${id}-err` : undefined,
    ]),
    "aria-invalid": error ? true : undefined,
  };
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block font-medium">
        {label}
      </label>
      {description ? (
        <p id={`${id}-desc`} className="text-sm text-muted">
          {description}
        </p>
      ) : null}
      {children(props)}
      {counter ? (
        <p id={`${id}-count`} className="text-sm text-muted">
          {counter}
        </p>
      ) : null}
      {error ? (
        <p id={`${id}-err`} className="text-sm font-medium text-danger">
          <span className="sr-only">Erreur : </span>
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** A group of related controls (checkboxes): `fieldset` + `legend`, same description wiring. */
export function FieldGroup({
  id,
  legend,
  description,
  error,
  children,
}: Readonly<{
  id: string;
  legend: string;
  description?: React.ReactNode;
  error?: string;
  children: React.ReactNode;
}>) {
  const describedBy = joinIds([description ? `${id}-desc` : undefined, error ? `${id}-err` : undefined]);
  return (
    <fieldset aria-describedby={describedBy} className="space-y-2">
      <legend className="font-medium">{legend}</legend>
      {description ? (
        <p id={`${id}-desc`} className="text-sm text-muted">
          {description}
        </p>
      ) : null}
      {children}
      {error ? (
        <p id={`${id}-err`} className="text-sm font-medium text-danger">
          <span className="sr-only">Erreur : </span>
          {error}
        </p>
      ) : null}
    </fieldset>
  );
}

/**
 * Button that stays focusable while busy or inactive (`aria-disabled`, no `disabled`): focus is
 * not thrown back to the page when a click starts an action.
 */
export function Button({
  children,
  variant = "secondary",
  inactive = false,
  type = "button",
  onClick,
}: Readonly<{
  children: React.ReactNode;
  variant?: "primary" | "secondary";
  inactive?: boolean;
  type?: "button" | "submit";
  onClick?: () => void;
}>) {
  const look =
    variant === "primary"
      ? "border border-accent bg-accent text-on-accent font-medium"
      : "border border-field bg-background text-foreground";
  return (
    <button
      type={type}
      aria-disabled={inactive || undefined}
      onClick={(event) => {
        if (inactive) {
          event.preventDefault();
          return;
        }
        onClick?.();
      }}
      className={`rounded-md px-4 py-2 aria-disabled:cursor-not-allowed aria-disabled:opacity-60 ${look}`}
    >
      {children}
    </button>
  );
}
