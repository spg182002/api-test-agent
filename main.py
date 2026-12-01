import os
from typing import Literal
from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

# Bug switches: set BUGS=B1,B2 before starting the server. Empty = clean API.
BUGS = {b.strip() for b in os.environ.get("BUGS", "").split(",") if b.strip()}
print(f"Active bugs: {sorted(BUGS) or 'none (clean API)'}")

app = FastAPI(title="Task Manager API")

tasks = {}
next_id = 1


class TaskIn(BaseModel):
    title: str = Field(max_length=100, description="Required, 1-100 characters")
    priority: int = Field(default=3, ge=1, le=5)
    status: Literal["open", "done"] = "open"


def check_title(title: str):
    if len(title) < 1 and "B1" not in BUGS:
        raise HTTPException(status_code=422, detail="title must not be empty")


@app.post("/tasks", status_code=201)
def create_task(task: TaskIn):
    global next_id
    check_title(task.title)
    new_task = {"id": next_id, "title": task.title,
                "priority": task.priority, "status": task.status}
    tasks[next_id] = new_task
    next_id += 1
    if "B8" in BUGS:
        return {**new_task, "priority": str(new_task["priority"])}
    return new_task


@app.get("/tasks")
def list_tasks(
    page: int = Query(1, ge=1),
    limit: int = Query(10, ge=1, le=50),
    status: Literal["open", "done"] | None = None,
):
    items = list(tasks.values())
    if status:
        items = [t for t in items if t["status"] == status]
    start = (page - 1) * limit
    if "B3" in BUGS and page == 1:
        start = 1
    return items[start:start + limit]


@app.get("/tasks/{task_id}")
def get_task(task_id: int):
    if task_id not in tasks:
        if "B2" in BUGS:
            return {}
        raise HTTPException(status_code=404, detail="Task not found")
    return tasks[task_id]


@app.put("/tasks/{task_id}")
def update_task(task_id: int, task: TaskIn):
    if task_id not in tasks:
        raise HTTPException(status_code=404, detail="Task not found")
    check_title(task.title)
    tasks[task_id]["title"] = task.title
    tasks[task_id]["priority"] = task.priority
    tasks[task_id]["status"] = task.status
    return tasks[task_id]


@app.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: int):
    if task_id not in tasks:
        raise HTTPException(status_code=404, detail="Task not found")
    if "B5" in BUGS:
        return
    del tasks[task_id]


API_KEYS = {"user-key": "user", "admin-key": "admin"}


@app.get("/admin/stats")
def admin_stats(x_api_key: str | None = Header(default=None)):
    if x_api_key not in API_KEYS:
        raise HTTPException(status_code=401, detail="Missing or invalid API key")
    if API_KEYS[x_api_key] != "admin" and "B6" not in BUGS:
        raise HTTPException(status_code=403, detail="Admin access required")
    items = list(tasks.values())
    return {
        "total": len(items),
        "open": sum(1 for t in items if t["status"] == "open"),
        "done": sum(1 for t in items if t["status"] == "done"),
    }