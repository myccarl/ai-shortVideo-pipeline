"""Channel-agnostic video generation service package."""

from services.generation.gate import BUSY_MESSAGE, get_generation_semaphore
from services.generation.notifier import (
    FeishuNotifier,
    Notifier,
    RecordedMessage,
    RecordingNotifier,
    RoutedNotifier,
)
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.persistence import GenerationPersistence
from services.generation.state import (
    DEFAULT_STYLE,
    ConversationData,
    ConversationStateStore,
    get_state_store,
)

from services.generation.web_notifier import (
    EventBroadcaster,
    InProcessEventBroadcaster,
    WebNotifier,
    get_event_broadcaster,
    mark_interrupted_projects,
)

__all__ = [
    "BUSY_MESSAGE",
    "ConversationData",
    "ConversationStateStore",
    "DEFAULT_STYLE",
    "EventBroadcaster",
    "FeishuNotifier",
    "GenerationOrchestrator",
    "GenerationPersistence",
    "InProcessEventBroadcaster",
    "Notifier",
    "RecordedMessage",
    "RecordingNotifier",
    "RoutedNotifier",
    "WebNotifier",
    "get_event_broadcaster",
    "get_generation_semaphore",
    "get_state_store",
    "mark_interrupted_projects",
]
