class GalleryError(Exception):
    '''Base class for gallery use-case errors.'''


class DirectoryNotIndexedError(GalleryError):
    '''The requested directory has no index document.'''


class MediaFileNotFoundError(GalleryError):
    '''The requested media or thumbnail file does not exist.'''


class PathOutsideRootError(GalleryError):
    '''The requested path is not inside any library.'''


class LibraryUnavailableError(PathOutsideRootError):
    '''The path is in a library whose folder is currently missing, so nothing can be written there.'''


class LibraryNotFoundError(GalleryError):
    '''No library with this name.'''


class InvalidLibraryError(GalleryError):
    '''A library can't be added with this name or folder.'''


class InvalidSettingError(GalleryError):
    '''A setting can't have this value.'''


class CollectionNotFoundError(GalleryError):
    '''No database collection with this name.'''


class InvalidGalleryChangeError(GalleryError):
    '''Gallery items can't be moved, renamed or removed like this.'''


class GalleryConflictError(GalleryError):
    '''The gallery has something in the way, or was changed since the request was prepared.'''


class LibraryConflictError(GalleryError):
    '''The change clashes with another library or with a job that is using this one.'''


class InvalidJobRequestError(GalleryError):
    '''A job submission was rejected (bad path, disabled feature, ...).'''


class GraphNotFoundError(GalleryError):
    '''No saved filtergraph with this ID.'''


class GraphConflictError(GalleryError):
    '''A save or delete clashes with another graph (name taken, changed meanwhile, still in use).'''


class PlaylistNotFoundError(GalleryError):
    '''No playlist with this ID.'''


class PlaylistConflictError(GalleryError):
    '''The playlist's name is taken, or it is being changed by someone else.'''


class PlaylistTooLongError(GalleryError):
    '''The change would put too many videos in the playlist.'''


class ProjectNotFoundError(GalleryError):
    '''No video project with this ID.'''


class ProjectConflictError(GalleryError):
    '''The video project was changed since it was loaded.'''


class InvalidProjectError(GalleryError):
    '''A video project, or an effect in it, can't be used like this.'''


class StudioAIUnavailableError(GalleryError):
    '''The ffstudio assistant is disabled because there is no Gemini API key.'''


class StudioAIError(GalleryError):
    '''A Gemini request failed or could not produce a valid filtergraph.'''


class UploadError(GalleryError):
    '''Base class for upload failures; `status_code` is the HTTP status the API reports.'''

    status_code = 400


class InvalidUploadError(UploadError):
    '''The destination or file path is not acceptable.'''

    status_code = 422


class UploadConflictError(UploadError):
    '''A file already exists at the target path.'''

    status_code = 409


class UploadIncompleteError(UploadError):
    '''The body ended before the declared size was received.'''

    status_code = 400


class UploadPermissionError(UploadError):
    '''The server user isn't allowed to write there.'''

    status_code = 403


class UploadStorageFullError(UploadError):
    '''The disk is full.'''

    status_code = 507


class AuthError(Exception):
    '''Base class for local authentication use-case errors.'''


class AuthNotConfiguredError(AuthError):
    '''The authentication backend was not configured.'''


class AuthSetupCompleteError(AuthError):
    '''The first local administrator has already been created.'''


class InvalidCredentialsError(AuthError):
    '''A username/password pair or session is not valid.'''


class AuthenticationRequiredError(AuthError):
    '''An authenticated user is required.'''


class PermissionDeniedError(AuthError):
    '''The authenticated user does not have the required permission.'''


class UserConflictError(AuthError):
    '''A username is already in use.'''


class UserNotFoundError(AuthError):
    '''No local user has this identifier.'''
