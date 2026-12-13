// Where the API lives. Empty = same origin (local dev, where FastAPI also serves this page).
// In production set it to the Azure Container Apps URL, e.g. "https://ppt-analyzer-api.<region>.azurecontainerapps.io".
window.PPT_API_BASE = "";

// Optional: a free Dropbox app key (dropbox.com/developers > Create app > Chooser) turns on Dropbox's
// own file picker. Without it, Dropbox works through a share link.
window.PPT_DROPBOX_APP_KEY = "";
