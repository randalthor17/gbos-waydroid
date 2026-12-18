package com.gbos.shared;

import android.content.res.AssetFileDescriptor;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.graphics.Bitmap;
import android.graphics.Point;
import android.media.ThumbnailUtils;
import android.net.Uri;
import android.os.CancellationSignal;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.FileObserver;
import android.os.ParcelFileDescriptor;
import android.os.StatFs;
import android.provider.DocumentsContract;
import android.provider.DocumentsContract.Document;
import android.provider.DocumentsContract.Root;
import android.provider.DocumentsProvider;
import android.system.ErrnoException;
import android.system.Os;
import android.util.Size;
import android.webkit.MimeTypeMap;

import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayDeque;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * "GBOS Shared" in the Files app: the PC folder that the PC's gb-share helper mounts at /mnt/gb-shared/folder, readable
 * only by this app (the folder above it is this app's alone, mode 0700). Files are read and written directly, not through
 * Android's media storage, so a change made on the PC shows at once. The root is listed only while the folder is mounted.
 */
public final class SharedProvider extends DocumentsProvider {
    static final String AUTHORITY = "com.gbos.shared.documents";
    static final String ROOT_ID = "shared";
    static final String ROOT_DOC = ROOT_ID + ":";
    static final File BASE = new File("/mnt/gb-shared");
    static final File DIR = new File(BASE, "folder");
    static final File PC_NAME = new File(BASE, "pc-name");
    static final int MAX_WATCHED = 16;
    static final int MAX_RESULTS = 100;

    static final String[] ROOT_COLUMNS = {Root.COLUMN_ROOT_ID, Root.COLUMN_FLAGS, Root.COLUMN_ICON, Root.COLUMN_TITLE,
            Root.COLUMN_SUMMARY, Root.COLUMN_DOCUMENT_ID, Root.COLUMN_AVAILABLE_BYTES};
    static final String[] DOC_COLUMNS = {Document.COLUMN_DOCUMENT_ID, Document.COLUMN_MIME_TYPE,
            Document.COLUMN_DISPLAY_NAME, Document.COLUMN_LAST_MODIFIED, Document.COLUMN_FLAGS, Document.COLUMN_SIZE};

    private Handler handler;
    private boolean wasAvailable;
    // the folders the Files app is showing: a change on either side refreshes them
    private final Map<String, FileObserver> watched = new LinkedHashMap<String, FileObserver>(16, 0.75f, true) {
        @Override
        protected boolean removeEldestEntry(Map.Entry<String, FileObserver> eldest) {
            if (size() <= MAX_WATCHED) return false;
            eldest.getValue().stopWatching();
            return true;
        }
    };

    @Override
    public boolean onCreate() {
        HandlerThread t = new HandlerThread("gbshared");
        t.start();
        handler = new Handler(t.getLooper());
        wasAvailable = available();
        // the PC mounts the folder some time after Android starts (and again after GBOS restarts): show or hide the root then
        handler.postDelayed(new Runnable() {
            @Override
            public void run() {
                boolean now = available();
                if (now != wasAvailable) {
                    wasAvailable = now;
                    notifyUri(DocumentsContract.buildRootsUri(AUTHORITY));
                }
                handler.postDelayed(this, 4000);
            }
        }, 4000);
        return true;
    }

    /** The PC folder is mounted (a different file system from the tmpfs it sits in). */
    static boolean available() {
        try {
            return Os.stat(DIR.getPath()).st_dev != Os.stat(BASE.getPath()).st_dev;
        } catch (ErrnoException e) {
            return false;
        }
    }

    // ---- roots -----------------------------------------------------------------------------------------------------

    @Override
    public Cursor queryRoots(String[] projection) {
        MatrixCursor c = new MatrixCursor(projection != null ? projection : ROOT_COLUMNS);
        if (!available()) return c;
        String summary = pcName();
        long free = -1;
        try {
            free = new StatFs(DIR.getPath()).getAvailableBytes();
        } catch (IllegalArgumentException ignored) {
        }
        MatrixCursor.RowBuilder r = c.newRow();
        r.add(Root.COLUMN_ROOT_ID, ROOT_ID);
        r.add(Root.COLUMN_FLAGS, Root.FLAG_SUPPORTS_CREATE | Root.FLAG_SUPPORTS_IS_CHILD | Root.FLAG_SUPPORTS_SEARCH
                | Root.FLAG_LOCAL_ONLY);
        r.add(Root.COLUMN_ICON, R.drawable.ic_shared);
        r.add(Root.COLUMN_TITLE, getContext().getString(R.string.app_name));
        r.add(Root.COLUMN_SUMMARY, summary != null ? summary : getContext().getString(R.string.summary_default));
        r.add(Root.COLUMN_DOCUMENT_ID, ROOT_DOC);
        if (free >= 0) r.add(Root.COLUMN_AVAILABLE_BYTES, free);
        return c;
    }

    /** The PC's name, which gb-share writes next to the folder. */
    static String pcName() {
        try {
            String s = new String(Files.readAllBytes(PC_NAME.toPath()), StandardCharsets.UTF_8).trim();
            return s.isEmpty() ? null : (s.length() > 64 ? s.substring(0, 64) : s);
        } catch (IOException | SecurityException e) {
            return null;
        }
    }

    // ---- documents -------------------------------------------------------------------------------------------------

    /** The file for a document id; never outside the shared folder, symlinks included. */
    static File fileFor(String docId) throws FileNotFoundException {
        if (docId == null || !docId.startsWith(ROOT_DOC)) throw new FileNotFoundException("unknown document " + docId);
        if (!available()) throw new FileNotFoundException("the PC folder is not available");
        String rel = docId.substring(ROOT_DOC.length());
        File f = rel.isEmpty() ? DIR : new File(DIR, rel);
        try {
            String base = DIR.getCanonicalPath(), path = f.getCanonicalPath();
            if (!path.equals(base) && !path.startsWith(base + "/")) throw new FileNotFoundException("outside the shared folder");
        } catch (IOException e) {
            throw new FileNotFoundException(e.getMessage());
        }
        return f;
    }

    static String docIdFor(File f) {
        String base = DIR.getPath(), path = f.getPath();
        return path.equals(base) ? ROOT_DOC : ROOT_DOC + path.substring(base.length() + 1);
    }

    static String parentOf(String docId) {
        int i = docId.lastIndexOf('/');
        return i < 0 ? ROOT_DOC : docId.substring(0, i);
    }

    static String mimeOf(File f) {
        if (f.isDirectory()) return Document.MIME_TYPE_DIR;
        String n = f.getName();
        int dot = n.lastIndexOf('.');
        if (dot >= 0) {
            String m = MimeTypeMap.getSingleton().getMimeTypeFromExtension(n.substring(dot + 1).toLowerCase(Locale.ROOT));
            if (m != null) return m;
        }
        return "application/octet-stream";
    }

    private void addRow(MatrixCursor c, String docId, File f) {
        boolean dir = f.isDirectory(), root = ROOT_DOC.equals(docId);
        String mime = mimeOf(f);
        int flags = 0;
        if (dir) {
            flags |= Document.FLAG_DIR_SUPPORTS_CREATE;
        } else {
            flags |= Document.FLAG_SUPPORTS_WRITE;
            if (mime.startsWith("image/")) flags |= Document.FLAG_SUPPORTS_THUMBNAIL;
        }
        if (!root) flags |= Document.FLAG_SUPPORTS_DELETE | Document.FLAG_SUPPORTS_RENAME | Document.FLAG_SUPPORTS_MOVE;
        MatrixCursor.RowBuilder r = c.newRow();
        r.add(Document.COLUMN_DOCUMENT_ID, docId);
        r.add(Document.COLUMN_MIME_TYPE, mime);
        r.add(Document.COLUMN_DISPLAY_NAME, root ? getContext().getString(R.string.app_name) : f.getName());
        r.add(Document.COLUMN_LAST_MODIFIED, f.lastModified());
        r.add(Document.COLUMN_FLAGS, flags);
        r.add(Document.COLUMN_SIZE, dir ? null : f.length());
    }

    @Override
    public Cursor queryDocument(String documentId, String[] projection) throws FileNotFoundException {
        File f = fileFor(documentId);
        if (!f.exists()) throw new FileNotFoundException(documentId);
        MatrixCursor c = new MatrixCursor(projection != null ? projection : DOC_COLUMNS);
        addRow(c, documentId, f);
        return c;
    }

    @Override
    public Cursor queryChildDocuments(String parentDocumentId, String[] projection, String sortOrder)
            throws FileNotFoundException {
        File parent = fileFor(parentDocumentId);
        MatrixCursor c = new MatrixCursor(projection != null ? projection : DOC_COLUMNS);
        File[] kids = parent.listFiles();
        if (kids != null) {
            for (File k : kids) addRow(c, docIdFor(k), k);
        }
        Uri uri = DocumentsContract.buildChildDocumentsUri(AUTHORITY, parentDocumentId);
        c.setNotificationUri(getContext().getContentResolver(), uri);
        watch(parentDocumentId, parent);
        return c;
    }

    @Override
    public Cursor querySearchDocuments(String rootId, String query, String[] projection) throws FileNotFoundException {
        MatrixCursor c = new MatrixCursor(projection != null ? projection : DOC_COLUMNS);
        String q = query.toLowerCase(Locale.ROOT);
        ArrayDeque<File> todo = new ArrayDeque<>();
        todo.add(fileFor(ROOT_DOC));
        while (!todo.isEmpty() && c.getCount() < MAX_RESULTS) {
            File[] kids = todo.removeFirst().listFiles();
            if (kids == null) continue;
            for (File k : kids) {
                if (k.getName().toLowerCase(Locale.ROOT).contains(q)) addRow(c, docIdFor(k), k);
                if (k.isDirectory() && !Files.isSymbolicLink(k.toPath())) todo.add(k);
                if (c.getCount() >= MAX_RESULTS) break;
            }
        }
        return c;
    }

    @Override
    public boolean isChildDocument(String parentDocumentId, String documentId) {
        if (parentDocumentId == null || documentId == null || !documentId.startsWith(ROOT_DOC)) return false;
        if (ROOT_DOC.equals(parentDocumentId)) return !ROOT_DOC.equals(documentId);
        return documentId.startsWith(parentDocumentId + "/");
    }

    // ---- reading and writing ---------------------------------------------------------------------------------------

    @Override
    public ParcelFileDescriptor openDocument(final String documentId, String mode, CancellationSignal signal)
            throws FileNotFoundException {
        File f = fileFor(documentId);
        // Plain "w" does not truncate on Android, so a shorter save would keep the end of the old file. Android's own
        // media storage treats "w" as "wt"; so does this ("rw" and "wa" are left as asked).
        int m = ParcelFileDescriptor.parseMode("w".equals(mode) ? "wt" : mode);
        if ((m & ParcelFileDescriptor.MODE_WRITE_ONLY) == 0 && (m & ParcelFileDescriptor.MODE_READ_WRITE) == 0) {
            return ParcelFileDescriptor.open(f, m);
        }
        try {
            return ParcelFileDescriptor.open(f, m, handler, new ParcelFileDescriptor.OnCloseListener() {
                @Override
                public void onClose(IOException e) {
                    changed(parentOf(documentId));
                }
            });
        } catch (IOException e) {
            throw new FileNotFoundException(e.getMessage());
        }
    }

    @Override
    public AssetFileDescriptor openDocumentThumbnail(String documentId, Point sizeHint, CancellationSignal signal)
            throws FileNotFoundException {
        File f = fileFor(documentId);
        final Bitmap bmp;
        try {
            bmp = ThumbnailUtils.createImageThumbnail(f, new Size(Math.max(sizeHint.x, 64), Math.max(sizeHint.y, 64)), signal);
        } catch (IOException e) {
            throw new FileNotFoundException(e.getMessage());
        }
        final ParcelFileDescriptor[] pipe;
        try {
            pipe = ParcelFileDescriptor.createPipe();
        } catch (IOException e) {
            throw new FileNotFoundException(e.getMessage());
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                try (FileOutputStream out = new ParcelFileDescriptor.AutoCloseOutputStream(pipe[1])) {
                    bmp.compress(Bitmap.CompressFormat.JPEG, 85, out);
                } catch (IOException ignored) {
                } finally {
                    bmp.recycle();
                }
            }
        }).start();
        return new AssetFileDescriptor(pipe[0], 0, AssetFileDescriptor.UNKNOWN_LENGTH);
    }

    // ---- changing ----------------------------------------------------------------------------------------------------

    static String cleanName(String name) throws FileNotFoundException {
        String n = name == null ? "" : name.replace('/', '_').replace('\0', '_').trim();
        if (n.isEmpty() || n.equals(".") || n.equals("..")) throw new FileNotFoundException("not a usable name: " + name);
        return n;
    }

    /** NAME in PARENT, or "NAME (1).ext" and so on when it is taken. */
    static File freeName(File parent, String name) {
        File f = new File(parent, name);
        if (!f.exists()) return f;
        int dot = name.lastIndexOf('.');
        String stem = dot > 0 ? name.substring(0, dot) : name, ext = dot > 0 ? name.substring(dot) : "";
        for (int i = 1; ; i++) {
            f = new File(parent, stem + " (" + i + ")" + ext);
            if (!f.exists()) return f;
        }
    }

    @Override
    public String createDocument(String parentDocumentId, String mimeType, String displayName)
            throws FileNotFoundException {
        File parent = fileFor(parentDocumentId);
        File f = freeName(parent, cleanName(displayName));
        try {
            boolean ok = Document.MIME_TYPE_DIR.equals(mimeType) ? f.mkdir() : f.createNewFile();
            if (!ok) throw new FileNotFoundException("could not create " + f.getName());
        } catch (IOException e) {
            throw new FileNotFoundException(e.getMessage());
        }
        changed(parentDocumentId);
        return docIdFor(f);
    }

    @Override
    public void deleteDocument(String documentId) throws FileNotFoundException {
        if (ROOT_DOC.equals(documentId)) throw new FileNotFoundException("the shared folder itself cannot be deleted");
        File f = fileFor(documentId);
        if (!deleteTree(f)) throw new FileNotFoundException("could not delete " + f.getName());
        revokeDocumentPermission(documentId);
        changed(parentOf(documentId));
    }

    static boolean deleteTree(File f) {
        if (f.isDirectory() && !Files.isSymbolicLink(f.toPath())) {
            File[] kids = f.listFiles();
            if (kids != null) for (File k : kids) if (!deleteTree(k)) return false;
        }
        return f.delete();
    }

    @Override
    public String renameDocument(String documentId, String displayName) throws FileNotFoundException {
        if (ROOT_DOC.equals(documentId)) throw new FileNotFoundException("the shared folder itself cannot be renamed");
        File f = fileFor(documentId);
        File to = new File(f.getParentFile(), cleanName(displayName));
        if (to.exists()) throw new IllegalStateException(to.getName() + " already exists");
        if (!f.renameTo(to)) throw new FileNotFoundException("could not rename " + f.getName());
        revokeDocumentPermission(documentId);
        changed(parentOf(documentId));
        return docIdFor(to);
    }

    @Override
    public String moveDocument(String sourceDocumentId, String sourceParentDocumentId, String targetParentDocumentId)
            throws FileNotFoundException {
        File f = fileFor(sourceDocumentId), target = fileFor(targetParentDocumentId);
        if (isChildDocument(sourceDocumentId, targetParentDocumentId) || sourceDocumentId.equals(targetParentDocumentId)) {
            throw new FileNotFoundException("a folder cannot be moved into itself");
        }
        File to = freeName(target, f.getName());
        if (!f.renameTo(to)) throw new FileNotFoundException("could not move " + f.getName());
        revokeDocumentPermission(sourceDocumentId);
        changed(sourceParentDocumentId);
        changed(targetParentDocumentId);
        return docIdFor(to);
    }

    // ---- change notifications ------------------------------------------------------------------------------------

    private void notifyUri(Uri uri) {
        getContext().getContentResolver().notifyChange(uri, null, 0);
    }

    private void changed(String parentDocId) {
        notifyUri(DocumentsContract.buildChildDocumentsUri(AUTHORITY, parentDocId));
    }

    /** Refresh a folder the Files app shows when something in it changes, on the PC or here. */
    private void watch(final String docId, File dir) {
        synchronized (watched) {
            if (watched.containsKey(docId)) return;
            final int mask = FileObserver.CREATE | FileObserver.DELETE | FileObserver.MOVED_FROM | FileObserver.MOVED_TO
                    | FileObserver.CLOSE_WRITE | FileObserver.ATTRIB | FileObserver.DELETE_SELF | FileObserver.MOVE_SELF;
            FileObserver o = new FileObserver(dir, mask) {
                private final AtomicBoolean pending = new AtomicBoolean();

                @Override
                public void onEvent(int event, String path) {
                    if ((event & (FileObserver.DELETE_SELF | FileObserver.MOVE_SELF)) != 0) {
                        synchronized (watched) {
                            watched.remove(docId);
                        }
                        stopWatching();
                    }
                    if (!pending.compareAndSet(false, true)) return;     // one refresh for a burst of changes
                    handler.postDelayed(new Runnable() {
                        @Override
                        public void run() {
                            pending.set(false);
                            changed(docId);
                        }
                    }, 300);
                }
            };
            o.startWatching();
            watched.put(docId, o);
        }
    }
}
