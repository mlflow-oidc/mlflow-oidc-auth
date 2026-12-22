import { apiRequest } from "./typed-http";

/** Every stored issue detection schedule, with its recorded writer (admin only). */
export const fetchIssueDetectionSchedules = async (signal?: AbortSignal) =>
  apiRequest("get", "/api/3.0/mlflow/issue-detection-schedules", { signal });

/** Run the schedule guard's check now; pauses every schedule that may not keep running. */
export const checkIssueDetectionSchedules = async () =>
  apiRequest("post", "/api/3.0/mlflow/issue-detection-schedules/check");
