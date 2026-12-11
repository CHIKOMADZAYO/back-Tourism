from django.urls import path
from .views import (
    DemandHeatmapView,
    NLPSearchExperiencesView,
    ProviderDispatchListView,
    ResolveShortageAlertView,
    RespondDispatchProposalView,
    TriggerBookingAllocationView,
)

urlpatterns = [
    path("heatmap/", DemandHeatmapView.as_view(), name="ai-heatmap"),
    path("nlp-search/", NLPSearchExperiencesView.as_view(), name="ai-nlp-search"),
    path("allocate/<int:booking_id>/", TriggerBookingAllocationView.as_view(), name="ai-allocate"),
    path("dispatches/", ProviderDispatchListView.as_view(), name="ai-dispatches"),
    path(
        "dispatches/<int:proposal_id>/respond/",
        RespondDispatchProposalView.as_view(),
        name="ai-dispatch-respond",
    ),
    path(
        "alerts/<int:alert_id>/resolve/",
        ResolveShortageAlertView.as_view(),
        name="ai-alert-resolve",
    ),
]
