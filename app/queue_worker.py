"""Private Vercel-generated subscriber; no browser-accessible callback endpoint."""
from pydantic import BaseModel, ConfigDict, Field
from vercel.queue import Topic, subscribe
from . import db, runtime


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: str = Field(pattern=r'^[a-f0-9]{32}$')


searches = Topic[SearchRequest]('jobhunt-searches')


@subscribe(topic=searches, consumer_group='jobhunt-search-worker', retry_after=60, max_concurrency=3)
async def run_search(request: SearchRequest) -> None:
    runtime.validate()
    db.check_schema()
    from .search_queue import process
    await process(request.run_id)
