import { ApiError } from "@/lib/api";
export function errorMessage(error: unknown, duplicateEmail = false): string {
  if (error instanceof ApiError) {
    if (error.status === 409)
      return duplicateEmail
        ? "A user with this email already exists."
        : "This change conflicts with the server state.";
    if (error.status === 401) return "Your session has expired. Please sign in again.";
    if (error.status === 403) return "You do not have permission to perform this action.";
    if (error.status === 422) return "Check the form values and try again.";
  }
  return "Something went wrong. Please try again.";
}
