import asyncio

from azure.ai.agentserver.responses import (
    CreateResponse,
    ResponseContext,
    ResponsesAgentServerHost,
    TextResponse,
)

from orchestration import run_workflow

app = ResponsesAgentServerHost()


@app.response_handler
async def handler(request: CreateResponse, context: ResponseContext, _cancellation_signal):
    user_input = await context.get_input_text() or ""
    reply = await asyncio.to_thread(run_workflow, user_input)
    return TextResponse(context, request, text=reply)


if __name__ == "__main__":
    app.run()
