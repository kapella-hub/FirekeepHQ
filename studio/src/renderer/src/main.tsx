import React from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";
import { isMacPlatform } from "./util";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("missing #root");

// The title bar is laid out around the window buttons, which macOS puts on the left.
document.documentElement.dataset.platform = isMacPlatform() ? "mac" : "other";

ReactDOM.createRoot(root).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
