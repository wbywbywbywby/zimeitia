"""记录每个工作流节点的阶段快照、进度和执行统计。"""

from time import perf_counter

from langgraph.errors import GraphInterrupt
from psycopg.types.json import Jsonb

from app.core.rollback import save_stage
from app.core.services.projects import set_progress
from app.core.state import AgentState
from app.core.usage import token_counts


async def run_node(state: AgentState, *, name, function, services, stage, waiting):
    """执行一个工作流步骤并记录当前进度。"""
    if stage and state.get("pending_action"):
        await save_stage(services.db, stage, state)
    # 等待节点的上游已将项目标记为等待人工决定。此时写入 running 会覆盖待办状态。
    if not waiting:
        await set_progress(services.db, state["project_id"], name, "running", "running")
    counts = []
    context = token_counts.set(counts)
    started = perf_counter()
    paused = False
    try:
        return await function(state, services)
    except GraphInterrupt:
        # 人工确认后会重新执行该节点，只记录恢复后的执行。
        paused = True
        raise
    finally:
        token_counts.reset(context)
        if not paused:
            stats = {
                "node": name,
                "duration_ms": round((perf_counter() - started) * 1000, 2),
                "tokens": sum(count for count in counts if count is not None),
                "incomplete": None in counts,
            }
            await services.db.execute(
                "UPDATE workflow_runs SET node_stats = node_stats || %s WHERE project_id = %s",
                (Jsonb([stats]), state["project_id"]),
            )
