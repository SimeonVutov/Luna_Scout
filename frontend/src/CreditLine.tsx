// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import "./creditLine.css";

const repository = "https://github.com/SimeonVutov/Luna_Scout";

/** Authorship, the license and how to cite, for visitors who never see the repository. */
export function CreditLine() {
  return <p className="credit-line">
    © 2026 Simeon Vutov
    {" · "}<a href={`${repository}/blob/main/LICENSE`} target="_blank" rel="noopener noreferrer">License</a>
    {" · "}<a href={`${repository}#license-and-citation`} target="_blank" rel="noopener noreferrer">How to cite</a>
  </p>;
}
