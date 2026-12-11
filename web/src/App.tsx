import { Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { CompareDiffPage } from "./pages/CompareDiffPage";
import { RunsConsolePage } from "./pages/RunsConsolePage";
import { TraceExplorerPage } from "./pages/TraceExplorerPage";

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Navigate to="/runs" replace />} />
        <Route path="runs">
          <Route index element={<RunsConsolePage />} />
          <Route path=":runId" element={<RunsConsolePage />} />
        </Route>
        <Route path="trials/:trialId" element={<TraceExplorerPage />} />
        <Route path="compare" element={<CompareDiffPage />} />
        <Route path="*" element={<Navigate to="/runs" replace />} />
      </Route>
    </Routes>
  );
}
