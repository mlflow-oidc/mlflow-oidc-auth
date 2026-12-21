import type { UserName } from "../types/user";

/** An entry of a picker: what is shown, and the identifier it stands for. */
export interface PickerOption {
  label: string;
  value: string;
}

export const toOption = (option: string | PickerOption): PickerOption =>
  typeof option === "string" ? { label: option, value: option } : option;

const byLabel = (a: PickerOption, b: PickerOption) =>
  a.label.localeCompare(b.label, undefined, { sensitivity: "base" }) ||
  a.value.localeCompare(b.value);

/** Several lists of options as one, in alphabetical order throughout. */
export const mergeOptions = (...lists: PickerOption[][]): PickerOption[] =>
  lists.flat().sort(byLabel);

/** Names as picker options, in alphabetical order whatever their case. */
export const nameOptions = (names: string[]): PickerOption[] =>
  names.map(toOption).sort(byLabel);

/**
 * Users as picker options labelled `Jane Smith (jsmith)`, or by the username alone when there is
 * no display name to add, in alphabetical order. The value is always the username.
 */
export const userOptions = (users: UserName[]): PickerOption[] =>
  users
    .map(({ username, display_name }) => {
      const name = display_name?.trim();
      return {
        label: name && name !== username ? `${name} (${username})` : username,
        value: username,
      };
    })
    .sort(byLabel);
