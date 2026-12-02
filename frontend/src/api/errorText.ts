// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

/** A message fit to show a user for anything that was thrown. */
export function errorText(error: unknown) {
  return error instanceof Error ? error.message : "Something went wrong.";
}
